"""Public connection identity and local administrative display-name updates."""
import unicodedata
from types import SimpleNamespace

from django.contrib.auth import get_user
from django.contrib.sessions.backends.db import SessionStore
from django.utils.crypto import constant_time_compare

from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .email_login import VERIFIED, fingerprint
from .models import CompanyIdentity
from .policy import is_enterprise_owner


def identity_payload(identity):
    return {
        "product": "tradeloom-enterprise",
        "protocol": 1,
        "companyId": str(identity.company_id),
        "companyName": identity.company_name,
    }


def normalized_company_name(value):
    if not isinstance(value, str):
        raise ValueError("公司名称格式无效。")
    name = value.strip()
    if not 1 <= len(name) <= 80 or any(
        unicodedata.category(character) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for character in name
    ):
        raise ValueError("公司名称须为 1 到 80 个字，不含控制字符。")
    return name


def can_rename_company(session_key):
    if not isinstance(session_key, str) or len(session_key) != 32 or any(
        character not in "abcdefghijklmnopqrstuvwxyz0123456789" for character in session_key
    ):
        return False
    session = SessionStore(session_key=session_key)
    user = get_user(SimpleNamespace(session=session))
    return bool(user.is_superuser and is_enterprise_owner(user)
                and session.get("_tradeloom_local_console") is None
                and constant_time_compare(str(session.get(VERIFIED, "")), fingerprint(user)))


@never_cache
@require_GET
def connection_info(request):
    request.get_host()
    identity = CompanyIdentity.objects.filter(pk=1).first()
    if identity is None:
        return JsonResponse({"detail": "公司连接信息暂不可用。"}, status=503)
    return JsonResponse(identity_payload(identity))
