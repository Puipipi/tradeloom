"""Authority for the personal workbench whose database belongs to one workspace."""
import hashlib
import hmac
import os

from django.core.exceptions import PermissionDenied

from .api import _native_bridge_authorized


def commercial_actor(request):
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        if user.is_active and user.is_staff:
            return "staff:" + str(user.pk)
        raise PermissionDenied
    key = os.environ.get("TRADELOOM_NATIVE_BRIDGE_KEY", "")
    if _native_bridge_authorized(request):
        return "personal-workspace"
    if len(key) == 64:
        expected = hmac.new(key.encode(), b"commercial-workspace-ui-v1", hashlib.sha256).hexdigest()
        supplied = request.headers.get("X-TradeLoom-Commercial-UI", "")
        if supplied.isascii() and hmac.compare_digest(expected, supplied):
            return "personal-workspace"
    raise PermissionDenied
