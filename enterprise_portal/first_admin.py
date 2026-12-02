"""Local installation bootstrap. An account exists only after mailbox proof."""
import secrets
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac

from . import login_mail
from .email_binding import normalize_address
from .models import EmailBindingChallenge, FirstAdminChallenge


def _lock_setup():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(618, 1401)")
    if get_user_model().objects.filter(is_superuser=True).exists():
        raise ValueError("首个管理员已创建，请使用已有账号。")
    if not login_mail.configured():
        raise ValueError("请先配置 SMTP。")


def _account(username, email):
    if not isinstance(username, str) or not 0 < len(username.strip()) <= 150:
        raise ValueError("请填写有效的管理员账号。")
    user = get_user_model()(username=username.strip(), email=normalize_address(email),
                            is_staff=True, is_superuser=True, is_active=True)
    try:
        user.full_clean(exclude=["password", "last_login", "date_joined"])
    except ValidationError:
        raise ValueError("管理员账号无效或已被使用。") from None
    return user


def _digest(token, code):
    return salted_hmac("enterprise-first-admin-code-v1", f"{token}:{code}").hexdigest()


@transaction.atomic
def send_first_admin_code(username, email):
    _lock_setup()
    user = _account(username, email)
    challenge = FirstAdminChallenge.objects.filter(pk=1).first()
    now = timezone.now()
    if challenge and now - challenge.last_sent_at < timedelta(seconds=60):
        raise ValueError("请等待 60 秒后重新发送验证码。")
    same_window = challenge and now - challenge.window_started_at < timedelta(hours=1)
    sends = challenge.sends_in_window if same_window else 0
    if sends >= 5:
        raise ValueError("本小时发送次数已达上限，请稍后再试。")
    token = secrets.token_urlsafe(32)
    code = f"{secrets.randbelow(100000000):08d}"
    try:
        login_mail.send_binding_code(user.email, code)
    except Exception:
        raise ValueError("验证码暂时无法发送，请检查 SMTP 配置和邮箱地址。") from None
    FirstAdminChallenge.objects.update_or_create(pk=1, defaults={
        "username": user.username, "email": user.email, "token": token,
        "code_digest": _digest(token, code), "attempts_left": 5,
        "expires_at": now + timedelta(minutes=5), "last_sent_at": now,
        "window_started_at": challenge.window_started_at if same_window else now,
        "sends_in_window": sends + 1,
    })


def verify_first_admin(username, email, password, code):
    with transaction.atomic():
        _lock_setup()
        user = _account(username, email)
        challenge = FirstAdminChallenge.objects.filter(pk=1).first()
        if not challenge or not challenge.attempts_left or challenge.expires_at <= timezone.now():
            raise ValueError("验证码已失效，请重新发送。")
        if (user.username, user.email) != (challenge.username, challenge.email):
            raise ValueError("账号或邮箱已更改，请向当前邮箱重新发送验证码。")
        if not isinstance(password, str) or not 0 < len(password) <= 4096:
            raise ValueError("请填写有效的管理员密码。")
        try:
            validate_password(password, user)
        except ValidationError:
            raise ValueError("密码未通过 Django 密码规则。") from None
        if (isinstance(code, str) and len(code) == 8 and code.isascii() and code.isdigit()
                and constant_time_compare(challenge.code_digest, _digest(challenge.token, code))):
            user.set_password(password)
            user.save()
            EmailBindingChallenge.objects.create(user=user, verified_email=user.email)
            challenge.delete()
            return
        challenge.attempts_left -= 1
        challenge.save(update_fields=["attempts_left"])
    raise ValueError("验证码不正确。连续错误 5 次后请重新发送。")
