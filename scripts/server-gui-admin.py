"""Local first-admin helper. Credentials enter only over redirected stdin."""
import json
import os
from pathlib import Path
import sys


def administrator_state():
    from django.contrib.auth import get_user_model
    from enterprise_portal.email_binding import normalize_address
    from enterprise_portal.models import EmailBindingChallenge

    administrators = get_user_model().objects.filter(is_superuser=True)
    has_admin = administrators.exists()
    active = [user for user in administrators.filter(is_active=True) if user.has_usable_password()]
    pending = EmailBindingChallenge.objects.filter(user__in=active).exclude(email="").exists()
    verified = False
    verified_addresses = dict(EmailBindingChallenge.objects.filter(user__in=active).values_list("user_id", "verified_email"))
    if not has_admin:
        state = "missing"
    elif not active:
        state = "inactive"
    else:
        state = "pending" if pending else "unbound"
        for user in active:
            try:
                address = normalize_address(user.email)
            except ValueError:
                continue
            state = "ready"
            verified |= verified_addresses.get(user.pk) == address
    return {
        "has_admin": has_admin,
        "admin_email_state": state,
        "admin_binding_pending": pending,
        "admin_email_verified": verified,
    }


def main():
    action = sys.argv[2]
    raw_root = Path(sys.argv[1]).absolute()
    backup = action in {"backup-status", "backup-start", "backup-verify"}
    root = raw_root if backup else raw_root.resolve()
    config = json.loads((root / "server-config.json").read_text(encoding="utf-8-sig"))
    secrets = json.loads((root / "secrets/service-secrets.json").read_text(encoding="utf-8-sig"))
    sys.path.insert(0, str(Path(config["runtime_root"]) / "python-packages"))
    sys.path.insert(0, config["app_root"])
    os.environ.update({
        "DJANGO_SETTINGS_MODULE": "config.enterprise_settings",
        "TRADELOOM_ENTERPRISE_SECRET_KEY": secrets["django_secret_key"],
        "TRADELOOM_ENTERPRISE_DATA_ROOT": str(root),
        "TRADELOOM_OPERATIONS_VAULT_DIR": str(root / "operations-vault"),
        "TRADELOOM_ENTERPRISE_ALLOWED_HOSTS": "127.0.0.1,localhost",
        "TRADELOOM_ENTERPRISE_BIND_HOST": "127.0.0.1",
        "TRADELOOM_ENTERPRISE_HTTPS": "0",
        "TRADELOOM_ENTERPRISE_DATABASE_ALLOW_REMOTE": "0",
        "TRADELOOM_DB_NAME": secrets["database_name"],
        "TRADELOOM_DB_USER": secrets["database_user"],
        "TRADELOOM_DB_PASSWORD": secrets["database_password"],
        "TRADELOOM_DB_HOST": "127.0.0.1",
        "TRADELOOM_DB_PORT": str(config["postgres_port"]),
    })

    import django
    django.setup()
    if action == "local-owner-session":
        from enterprise_portal.local_owner import issue

        marker = Path(__file__).resolve().parent.parent / "local-owner-edition.json"
        if sys.stdout.isatty() or marker.read_text(encoding="utf-8") != '{"format":1,"edition":"local-owner"}':
            return {"ok": False}
        from enterprise_portal.models import CompanyIdentity
        company = CompanyIdentity.objects.filter(pk=1).values_list("company_id", flat=True).first()
        return {"ok": True, "sessionKey": issue(), "companyId": str(company) if company else None}
    if backup:
        from django.conf import settings
        from server_database_backup import handle

        settings.DATABASES["default"].setdefault("OPTIONS", {}).update(
            connect_timeout=5, options="-c statement_timeout=5000",
        )
        return handle(root, config, secrets, action)
    from enterprise_portal import login_mail
    from enterprise_portal.email_binding import confirm_binding, start_binding
    from enterprise_portal.first_admin import send_first_admin_code, verify_first_admin
    from enterprise_portal.models import EmailBindingChallenge

    def response(ok, message=None, **extra):
        result = {"ok": ok, **administrator_state(), **login_mail.configuration_status(), **extra}
        if message:
            result["message"] = message
        return result

    if action in {"company-read", "company-save"}:
        from enterprise_portal.company_identity import can_rename_company, identity_payload, normalized_company_name
        from enterprise_portal.models import CompanyIdentity
        try:
            identity = CompanyIdentity.objects.get(pk=1)
            if action == "company-save":
                line = sys.stdin.readline(4097)
                if len(line) > 4096:
                    raise ValueError("公司名称格式无效。")
                payload = json.loads(line)
                if not isinstance(payload, dict) or set(payload) != {"companyName", "sessionKey"}:
                    raise ValueError("公司名称格式无效。")
                if not can_rename_company(payload["sessionKey"]):
                    return {"ok": False, "message": "请使用当前服务器的已验证管理员会话。"}
                identity.company_name = normalized_company_name(payload["companyName"])
                identity.save(update_fields=["company_name"])
            return {"ok": True, "company": identity_payload(identity)}
        except (CompanyIdentity.DoesNotExist, ValueError):
            return {"ok": False, "message": "公司信息不可用，或公司名称不符合格式要求。"}
    if action == "status":
        return response(True)
    if action not in {"create", "mail"}:
        return response(False, "不支持的管理员操作。")
    # Read one bounded JSON document and never echo it or raw exceptions.
    try:
        line = sys.stdin.readline(65537)
        if len(line) > 65536:
            raise ValueError("Payload too long.")
        payload = json.loads(line)
    except ValueError:
        return response(False, "管理员操作参数无效。")
    if not isinstance(payload, dict):
        return response(False, "管理员操作参数无效。")

    if action == "mail":
        operation = payload.get("operation")
        username = payload.get("username")
        try:
            if operation in ("smtp", "smtp-replace") and set(payload) == {"operation", "smtp"}:
                try:
                    login_mail.configure(payload["smtp"], replace=(operation == "smtp-replace"))
                except Exception:
                    return response(False, "发信配置未保存，请核对参数或本机密钥存储。")
                return response(True, "发信配置已保存。")
            if operation in ("bind-email", "bind-email-start") and set(payload) == {"operation", "username", "email"}:
                start_binding(username, payload["email"])
            elif operation == "bind-email-resend" and set(payload) == {"operation", "username"}:
                start_binding(username)
            elif operation == "bind-email-verify" and set(payload) == {"operation", "username", "code"}:
                confirm_binding(username, payload["code"])
                return response(True, "邮箱绑定已验证。该账号须重新进行两步登录。",
                                binding_confirmation_required=False)
            else:
                return response(False, "邮件设置参数无效。")
        except ValueError as exc:
            pending = isinstance(username, str) and EmailBindingChallenge.objects.filter(
                user__username=username.strip()
            ).exclude(email="").exists()
            return response(False, str(exc), binding_confirmation_required=bool(pending))
        return response(True, "已发送绑定验证码。验证后新邮箱才会用于登录。",
                        binding_confirmation_required=True)

    try:
        if set(payload) == {"username", "email"}:
            send_first_admin_code(payload["username"], payload["email"])
            return response(True, "已发送验证码。验证成功后才会创建管理员。")
        if set(payload) == {"username", "email", "password", "code"}:
            verify_first_admin(payload["username"], payload["email"], payload["password"], payload["code"])
            return response(True, "首个管理员已创建，邮箱已验证。")
        return response(False, "首个管理员参数无效。")
    except ValueError as exc:
        return response(False, str(exc))

if __name__ == "__main__":
    try:
        result = main()
    except Exception:
        if len(sys.argv) > 2 and sys.argv[2] in {"backup-status", "backup-start", "backup-verify"}:
            result = {"ok": False, "code": "failed"}
        else:
            result = {"ok": False, "message": "管理员操作失败。请确认本安装的服务与数据库正常；账号信息未输出。"}
    print(json.dumps(result, ensure_ascii=True))
    sys.exit(0 if result.get("ok") else 1)
