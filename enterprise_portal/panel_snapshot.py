"""Revalidate one authorized, read-only desktop panel without replacing the page."""
from hashlib import sha256

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.template.loader import render_to_string
from django.utils.cache import patch_vary_headers

from .policy import ui_policy_snapshot


def render_snapshot(request, page, partial, context):
    # Called only after each view's existing verified-session and data gates.
    revision = getattr(request, "enterprise_policy_revision", None) or ui_policy_snapshot(request.user)["ui_revision"]
    requested = request.headers.get("X-TradeLoom-Panel")
    if requested is not None and requested != revision:
        return HttpResponse(status=403)
    html = render_to_string(partial, context, request=request)
    version = sha256((revision + html).encode()).hexdigest()
    if requested is None:
        response = render(request, page, {**context, "desktop_snapshot": html, "snapshot_version": version})
    elif request.headers.get("X-TradeLoom-Version") == version:
        response = HttpResponse(status=204)
    else:
        response = JsonResponse({"revision": revision, "version": version, "html": html,
                                 "count": context["page"].paginator.count if "customers" in context else None})
    patch_vary_headers(response, ("X-TradeLoom-Panel", "X-TradeLoom-Version", "Cookie"))
    response["Cache-Control"] = "private, no-store"
    return response
