"""Owner-only, explicit handoff receipts for accepted sitemap review tasks."""
import json
import secrets

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Case, F, IntegerField, Value, When
from django.http import JsonResponse
from django.middleware.csrf import get_token
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_POST

from .email_login import is_verified_enterprise_session
from .models import OwnerSitemapDelivery, OwnerSitemapReviewTask
from .policy import capability_policy, is_enterprise_owner

INBOX_LIMIT = 20
MAX_EVENT_COUNT = 5_000
MAX_SITEMAP_COUNT = 20
RECEIPT_STATES = {"queued", "unconfirmed", "not_sent"}


def _allowed(request):
    if not is_verified_enterprise_session(request) or not is_enterprise_owner(request.user):
        return False
    policy = capability_policy(request.user)
    return all(policy.get(key, False) for key in ("owner_tools", "local_workbench", "business_data", "batch_detail"))


def _response(data, status=200):
    response = JsonResponse(data, status=status)
    response["Cache-Control"] = "no-store"
    return response


def _counts(event):
    summary = event.summary if isinstance(event.summary, dict) else {}
    counts = {}
    for key in ("added", "removed", "modified", "total"):
        value = summary.get(key)
        counts[key] = min(MAX_EVENT_COUNT, value) if type(value) is int and value >= 0 else 0
    value = summary.get("sitemaps")
    counts["sitemaps"] = min(MAX_SITEMAP_COUNT, value) if type(value) is int and value >= 0 else 0
    return counts


def _json_body(request, expected_keys):
    if request.GET or request.FILES or request.content_type != "application/json" or len(request.body) > 1024:
        return None
    try:
        body = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(body, dict) or set(body) != expected_keys:
        return None
    return body


@login_required
@never_cache
@require_GET
def inbox(request):
    if not _allowed(request) or request.GET:
        return _response({"detail": "商品资料交付队列仅供已验证的企业老板使用。"}, status=403)
    tasks = list(OwnerSitemapReviewTask.objects.filter(
        event__owner=request.user, event__monitor__owner=request.user,
        status=OwnerSitemapReviewTask.Status.PENDING,
    ).annotate(
        delivery_status=F("delivery__status"),
        delivery_priority=Case(
            When(delivery__status__in=(OwnerSitemapDelivery.Status.READY,
                                       OwnerSitemapDelivery.Status.NOT_SENT), then=Value(0)),
            When(delivery__isnull=True, then=Value(0)),
            default=Value(1), output_field=IntegerField(),
        ),
    ).select_related("event").order_by("delivery_priority", "accepted_at", "id")[:INBOX_LIMIT])
    items = [{
        "task_id": task.pk,
        "event_revision": task.event.revision,
        "counts": _counts(task.event),
        "delivery_status": task.delivery_status or OwnerSitemapDelivery.Status.READY,
        "accepted_at": task.accepted_at,
    } for task in tasks]
    return _response({"items": items, "csrf_token": get_token(request)})


@login_required
@never_cache
@csrf_protect
@require_POST
def claim(request, task_id):
    if not _allowed(request):
        return _response({"detail": "商品资料交付队列仅供已验证的企业老板使用。"}, status=403)
    if _json_body(request, set()) is None:
        return _response({"detail": "交付认领请求无效。"}, status=400)
    session_key = request.session.session_key
    if not session_key:
        return _response({"detail": "当前登录会话无效。"}, status=403)

    with transaction.atomic():
        task = OwnerSitemapReviewTask.objects.select_for_update().filter(
            event__owner=request.user, event__monitor__owner=request.user,
            pk=task_id, status=OwnerSitemapReviewTask.Status.PENDING,
        ).select_related("event").first()
        if task is None:
            return _response({"detail": "未找到可交付的商品资料任务。"}, status=404)
        delivery = OwnerSitemapDelivery.objects.select_for_update().filter(task=task).first()
        if delivery is None:
            delivery = OwnerSitemapDelivery(task=task)
        elif delivery.status not in (OwnerSitemapDelivery.Status.READY, OwnerSitemapDelivery.Status.NOT_SENT):
            return _response({"detail": "此任务已有未完成或已记录的交付尝试。"}, status=409)

        salt = secrets.token_hex(16)
        delivery.status = OwnerSitemapDelivery.Status.SENDING
        delivery.attempt_id = secrets.token_hex(16)
        delivery.session_salt = salt
        delivery.session_digest = salted_hmac(
            "owner-sitemap-delivery-session", f"{salt}:{session_key}", algorithm="sha256"
        ).hexdigest()
        delivery.claimed_at = timezone.now()
        delivery.save()

    return _response({
        "task_id": task.pk,
        "attempt_id": delivery.attempt_id,
        "event_revision": task.event.revision,
        "counts": _counts(task.event),
        "delivery_status": delivery.status,
    })


@login_required
@never_cache
@csrf_protect
@require_POST
def receipt(request, task_id):
    if not _allowed(request):
        return _response({"detail": "商品资料交付队列仅供已验证的企业老板使用。"}, status=403)
    body = _json_body(request, {"attempt_id", "status"})
    if (body is None or not isinstance(body["attempt_id"], str)
            or len(body["attempt_id"]) != 32
            or any(char not in "0123456789abcdef" for char in body["attempt_id"])
            or not isinstance(body["status"], str) or body["status"] not in RECEIPT_STATES):
        return _response({"detail": "交付回执无效。"}, status=400)
    session_key = request.session.session_key
    if not session_key:
        return _response({"detail": "当前登录会话无效。"}, status=403)

    with transaction.atomic():
        task = OwnerSitemapReviewTask.objects.select_for_update().filter(
            event__owner=request.user, event__monitor__owner=request.user,
            pk=task_id, status__in=(OwnerSitemapReviewTask.Status.PENDING,
                                    OwnerSitemapReviewTask.Status.COMPLETED),
        ).first()
        if task is None:
            return _response({"detail": "未找到此账号的商品资料任务。"}, status=404)
        delivery = OwnerSitemapDelivery.objects.select_for_update().filter(task=task).first()
        if delivery is None or delivery.attempt_id != body["attempt_id"]:
            return _response({"detail": "未找到此交付尝试。"}, status=404)
        expected = salted_hmac(
            "owner-sitemap-delivery-session", f"{delivery.session_salt}:{session_key}", algorithm="sha256"
        ).hexdigest()
        if not constant_time_compare(delivery.session_digest, expected):
            return _response({"detail": "未找到此交付尝试。"}, status=404)
        target = body["status"]
        if delivery.status == target:
            return _response({"task_id": task.pk, "delivery_status": delivery.status})
        if delivery.status != OwnerSitemapDelivery.Status.SENDING:
            return _response({"detail": "此交付尝试已记录不同结果。"}, status=409)
        delivery.status = target
        delivery.save(update_fields=["status", "updated_at"])

    return _response({"task_id": task.pk, "delivery_status": delivery.status})
