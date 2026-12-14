"""Private LocalOwner desktop sessions. No HTTP entry point can issue them."""
import json
import os
import tempfile
from pathlib import Path

from django.contrib.auth import get_user_model, login
from django.contrib.sessions.backends.db import SessionStore
from django.db import transaction
from django.http import HttpRequest
from django.utils.crypto import constant_time_compare, salted_hmac

from . import local_console
from .policy import can_view_business_workflows

LOCAL_OWNER = "tradeloom_windows_owner_v1"


def _installation():
    root, port = local_console.installation()
    if root != Path(os.environ["LOCALAPPDATA"]) / "TradeLoomLocalOwner" / "Data":
        raise local_console.LocalConsoleUnavailable
    return root, port


def _proof(user, root, port, session_key):
    from .email_login import fingerprint
    return salted_hmac("tradeloom-windows-owner", json.dumps([
        str(root), port, session_key, fingerprint(user),
    ]), algorithm="sha256").hexdigest()


def _eligible(user):
    return user.is_active and user.is_superuser and can_view_business_workflows(user)


@transaction.atomic
def issue():
    root, port = _installation()
    binding = root / "secrets" / "local-owner.dpapi"
    users = get_user_model().objects.select_for_update()
    if binding.exists():
        identity = json.loads(local_console.dpapi(binding.read_bytes(), protect=False))
        user = users.get(pk=identity["id"])
        if identity != _identity(root, user) or not _eligible(user):
            raise local_console.LocalConsoleUnavailable
    else:
        # Never guess among administrators or replace a revoked identity.
        if users.exists():
            user = users.get(is_superuser=True)
            if not _eligible(user):
                raise local_console.LocalConsoleUnavailable
        else:
            user = get_user_model().objects.create_superuser(username="local_owner", password=None)
        protected = local_console.dpapi(json.dumps(_identity(root, user)).encode(), protect=True)
        transaction.on_commit(lambda: _install_binding(binding, protected))
    request = HttpRequest()
    request.session = SessionStore()
    login(request, user, backend="django.contrib.auth.backends.ModelBackend")
    request.session[LOCAL_OWNER] = _proof(user, root, port, request.session.session_key)
    request.session.set_expiry(12 * 3600)
    request.session.save()
    return request.session.session_key


def _install_binding(binding, protected):
    # DPAPI is Windows-only. os.rename on Windows refuses an existing target.
    # An interrupted first run can rebind the same committed, sole owner.
    with tempfile.NamedTemporaryFile(dir=binding.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_bytes(protected)
        temporary.rename(binding)
    finally:
        temporary.unlink(missing_ok=True)


def _identity(root, user):
    return {"version": 1, "root": str(root), "id": user.pk, "joined": user.date_joined.isoformat()}


def _valid_proof(session, user, root, port):
    if not _eligible(user) or not constant_time_compare(
        session.get(LOCAL_OWNER, ""), _proof(user, root, port, session.session_key)
    ):
        return False
    # Opening the desktop is not a lifetime grant. A missing, unreadable or
    # replaced CurrentUser binding invalidates the session on its next request.
    try:
        binding = root / "secrets" / "local-owner.dpapi"
        identity = json.loads(local_console.dpapi(binding.read_bytes(), protect=False))
    except (local_console.LocalConsoleUnavailable, OSError, ValueError):
        return False
    return identity == _identity(root, user)


def verified_backup(session, user):
    """Offline helper: require the installation's protected Windows identity again."""
    root, port = _installation()
    return _valid_proof(session, user, root, port)


def verified(request):
    if LOCAL_OWNER not in request.session or not hasattr(request, "META"):
        return False
    try:
        root, port = _installation()
        return (request.META.get("REMOTE_ADDR") == "127.0.0.1"
                and request.get_host() == f"127.0.0.1:{port}" and not request.is_secure()
                and not any(key in {"HTTP_FORWARDED", "HTTP_X_REAL_IP", "HTTP_VIA"}
                            or key.startswith("HTTP_X_FORWARDED_") for key in request.META)
                and _valid_proof(request.session, request.user, root, port))
    except (local_console.LocalConsoleUnavailable, OSError, ValueError, KeyError):
        return False
