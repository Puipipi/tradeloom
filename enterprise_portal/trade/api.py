"""Same-origin, owner-only endpoints for the split products pane."""
from __future__ import annotations

import logging
from functools import wraps

from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_POST

from workbench.intake.api import _json_object

from enterprise_portal.email_login import is_verified_enterprise_session
from enterprise_portal.policy import capability_policy

from . import client, service

logger = logging.getLogger(__name__)

ERROR_STATUS = {
    "invalid_json": 400, "duplicate_json_key": 400, "invalid_arguments": 400,
    "invalid_sku_selection": 400, "invalid_markets": 400, "invalid_lookback": 400,
    "invalid_cursor": 400, "invalid_run": 404, "stale_run": 409,
    "no_valid_hs6": 422, "trade_bad_request": 400, "trade_invalid_response": 502,
    "trade_duplicate_rows": 502, "trade_truncated": 502,
    "trade_response_too_large": 502, "trade_unavailable": 502, "trade_rate_limited": 429,
}


def _error(code: str, status: int | None = None) -> JsonResponse:
    return JsonResponse({"ok": False, "error_code": code}, status=status or ERROR_STATUS.get(code, 400))


def _guard(view):
    @wraps(view)
    def wrapper(request: HttpRequest, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except client.TradeError as exc:
            logger.warning("Trade preview failed: %s", exc.code)
            return _error(exc.code)
        except service.TradeRequestError as exc:
            code = str(exc) if str(exc) in ERROR_STATUS else "invalid_arguments"
            return _error(code)
        except ValueError as exc:
            code = str(exc) if str(exc) in ERROR_STATUS else "invalid_arguments"
            return _error(code)
    return wrapper


def _owner_only(request: HttpRequest) -> None:
    if (not is_verified_enterprise_session(request)
            or not capability_policy(request.user)["batch_detail"]):
        raise PermissionDenied


@require_GET
@never_cache
@_guard
def state(request: HttpRequest) -> JsonResponse:
    _owner_only(request)
    if set(request.GET.keys()) - {"sku_id"}:
        return _error("invalid_arguments")
    sku_ids = request.GET.getlist("sku_id") or None
    if sku_ids is not None and len(sku_ids) > service.MAX_SKUS:
        return _error("invalid_sku_selection")
    payload = service.state(request.user, sku_ids)
    payload["ok"] = True
    return JsonResponse(payload)


@require_POST
@csrf_protect
@never_cache
@_guard
def sync(request: HttpRequest) -> JsonResponse:
    _owner_only(request)
    if request.GET:
        return _error("invalid_arguments")
    body = _json_object(request, max_bytes=8192)
    payload = service.start_or_continue_sync(request.user, body)
    payload["ok"] = True
    return JsonResponse(payload)
