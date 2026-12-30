"""Explicit, owner-private Cloudflare DNS snapshots through the protected ops vault."""
from __future__ import annotations

import hashlib
import http.client
import json
import re
import ssl
import time
from collections import Counter
from urllib import error, request

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from . import operations
from .operations_ai import NoRedirect
from .models import EnterpriseOwnerDnsChangeEvent, EnterpriseOwnerDnsMonitor
from .operations_store import StoreUnavailable

API_BASE = "https://api.cloudflare.com/client/v4"
MAX_RESPONSE_BYTES = 262_144
MAX_PAGES = 20
MAX_RECORDS = 2_000
TIMEOUT_SECONDS = 10
MAX_CHECK_SECONDS = 45
DNS_FIELDS = ("name", "type", "content", "ttl", "proxied", "priority", "data", "settings")


class CheckFailure(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _keyed(value: str, salt: str) -> str:
    return salted_hmac(salt, value, secret=settings.SECRET_KEY, algorithm="sha256").hexdigest()


@sensitive_variables("token")
def _http_get(url: str, token: str, *, timeout=TIMEOUT_SECONDS):
    req = request.Request(url, method="GET", headers={"Authorization": "Bearer " + token,
                                                       "Accept": "application/json"})
    opener = request.build_opener(NoRedirect(), request.HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(req, timeout=timeout) as response:
            status, final_url = response.getcode(), response.geturl()
            body = response.read(MAX_RESPONSE_BYTES + 1)
    except error.HTTPError as exc:
        raise CheckFailure("provider_redirect_refused" if 300 <= exc.code < 400 else "provider_http_error") from None
    except (OSError, error.URLError, http.client.HTTPException):
        raise CheckFailure("provider_unavailable") from None
    return status, final_url, body


def _provider_json(url: str, token: str, transport=None, *, timeout=TIMEOUT_SECONDS):
    try:
        if transport is None:
            status, final_url, body = _http_get(url, token, timeout=timeout)
        else:
            status, final_url, body = transport(url, token)
    except CheckFailure:
        raise
    except Exception:
        raise CheckFailure("provider_unavailable") from None
    if status != 200:
        raise CheckFailure("provider_http_error")
    if final_url != url:
        raise CheckFailure("provider_redirect_refused")
    if not isinstance(body, (bytes, bytearray)) or len(body) > MAX_RESPONSE_BYTES:
        raise CheckFailure("provider_response_too_large")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise CheckFailure("provider_invalid_response") from None
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise CheckFailure("provider_invalid_response")
    return payload.get("result"), payload.get("result_info")


@sensitive_variables("token")
def _configured_credentials():
    store = operations.vault()
    meta = store.metadata()
    if not all(meta.get(slot, {}).get("configured") is True for slot in
               ("cloudflare_api_token", "cloudflare_zone_id")):
        raise CheckFailure("cloudflare_not_configured")
    zone = store._read_for_provider("cloudflare_zone_id")
    token = store._read_for_provider("cloudflare_api_token")
    if not isinstance(zone, str) or not re.fullmatch(r"[0-9a-fA-F]{32}", zone):
        raise CheckFailure("cloudflare_configuration_invalid")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,16384}", token):
        raise CheckFailure("cloudflare_configuration_invalid")
    return zone.lower(), token


@sensitive_variables("token")
def _fetch_complete_snapshot(zone: str, token: str, expected_zone_fingerprint="", transport=None):
    deadline = time.monotonic() + MAX_CHECK_SECONDS
    def get(url):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CheckFailure("provider_timeout")
        return _provider_json(url, token, transport, timeout=min(TIMEOUT_SECONDS, remaining))

    zone_url = f"{API_BASE}/zones/{zone}"
    zone_result, _ = get(zone_url)
    if not isinstance(zone_result, dict) or zone_result.get("id") != zone:
        raise CheckFailure("cloudflare_zone_unverified")
    name = zone_result.get("name")
    if not isinstance(name, str) or len(name) > 253:
        raise CheckFailure("cloudflare_zone_unverified")
    zone_fingerprint = _keyed(zone, "tradeloom-owner-dns-zone-v1")
    if expected_zone_fingerprint and expected_zone_fingerprint != zone_fingerprint:
        raise CheckFailure("cloudflare_zone_changed_rebind_required")
    rows = []
    seen_record_ids = set()
    total_pages = None
    total_count = None
    for page in range(1, MAX_PAGES + 1):
        url = f"{API_BASE}/zones/{zone}/dns_records?per_page=100&page={page}"
        result, info = get(url)
        if not isinstance(result, list):
            raise CheckFailure("cloudflare_invalid_response")
        if not isinstance(info, dict):
            raise CheckFailure("cloudflare_pagination_missing")
        pagination = info.get("pagination") if isinstance(info.get("pagination"), dict) else info
        pages = pagination.get("total_pages")
        if isinstance(pages, bool) or not isinstance(pages, int) or not 1 <= pages <= MAX_PAGES:
            raise CheckFailure("cloudflare_pagination_invalid")
        count = pagination.get("total_count")
        if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= MAX_RECORDS:
            raise CheckFailure("cloudflare_pagination_invalid")
        if total_pages is None:
            total_pages = pages
            total_count = count
        elif pages != total_pages:
            raise CheckFailure("cloudflare_pagination_changed")
        elif count != total_count:
            raise CheckFailure("cloudflare_pagination_changed")
        expected_pages = max(1, (count + 99) // 100)
        if pages != expected_pages:
            raise CheckFailure("cloudflare_pagination_incomplete")
        reported_page = pagination.get("page")
        per_page = pagination.get("per_page")
        reported_count = pagination.get("count")
        if (isinstance(reported_page, bool) or reported_page != page
                or isinstance(per_page, bool) or per_page != 100
                or isinstance(reported_count, bool) or reported_count != len(result)):
            raise CheckFailure("cloudflare_pagination_incomplete")
        expected_page_count = min(100, max(0, count - ((page - 1) * 100)))
        if len(result) != expected_page_count:
            raise CheckFailure("cloudflare_pagination_incomplete")
        for record in result:
            if not isinstance(record, dict) or not all(isinstance(record.get(field), str) for field in ("name", "type", "content")):
                raise CheckFailure("cloudflare_record_invalid")
            record_id = record.get("id")
            if not isinstance(record_id, str) or not record_id or record_id in seen_record_ids:
                raise CheckFailure("cloudflare_duplicate_record")
            seen_record_ids.add(record_id)
            canonical = {key: record[key] for key in DNS_FIELDS if key in record}
            try:
                encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                                     allow_nan=False)
            except (TypeError, ValueError):
                raise CheckFailure("cloudflare_record_invalid") from None
            rows.append(_keyed(encoded, "tradeloom-owner-dns-record-v1"))
            if len(rows) > MAX_RECORDS:
                raise CheckFailure("cloudflare_record_limit")
        if page == total_pages:
            break
    else:
        raise CheckFailure("cloudflare_pagination_incomplete")
    if len(rows) != total_count:
        raise CheckFailure("cloudflare_pagination_incomplete")
    rows.sort()
    fingerprint = _keyed(json.dumps(rows, separators=(",", ":")), "tradeloom-owner-dns-set-v1")
    return zone_fingerprint, fingerprint, rows


def _owned_monitor(owner):
    return EnterpriseOwnerDnsMonitor.objects.filter(owner=owner).first()


def register(owner):
    monitor, created = EnterpriseOwnerDnsMonitor.objects.get_or_create(owner=owner)
    return monitor, created


def rebind(owner, monitor_id):
    """Explicitly drop only the current Zone anchor/baseline; prior events stay append-only."""
    with transaction.atomic():
        monitor = EnterpriseOwnerDnsMonitor.objects.select_for_update().filter(
            owner=owner, pk=monitor_id,
        ).first()
        if monitor is None:
            raise CheckFailure("monitor_not_found")
        if monitor.status != "zone_changed":
            raise CheckFailure("rebind_not_required")
        monitor.zone_fingerprint = ""
        monitor.baseline_fingerprint = ""
        monitor.current_fingerprint = ""
        monitor.record_fingerprints = []
        monitor.baseline_at = None
        monitor.last_checked_at = None
        monitor.status = "registered"
        monitor.revision += 1
        monitor.save(update_fields=["zone_fingerprint", "baseline_fingerprint", "current_fingerprint",
                                    "record_fingerprints", "baseline_at", "last_checked_at", "status", "revision", "updated_at"])
        return monitor.revision


def owner_projection(owner):
    monitor = _owned_monitor(owner)
    if monitor is None:
        return None, []
    events = list(EnterpriseOwnerDnsChangeEvent.objects.filter(owner=owner, monitor=monitor)
                  .order_by("-revision")[:20])
    return monitor, events


def display_status(monitor, events):
    if not monitor:
        return ""
    if monitor.status != "ready":
        return {
            "registered": "尚未检查",
            "zone_changed": "监控的域名已变化，请核对后重新绑定",
            "unavailable": "这次未读到完整记录，原有对照资料未改",
        }.get(monitor.status, "状态待核对")
    if getattr(monitor, "baseline_at", None) and monitor.last_checked_at == monitor.baseline_at:
        return "首次读取完成，已留作下次对照"
    event = next((row for row in events if row.revision == monitor.revision), None)
    if event:
        if not isinstance(event.summary, dict) or not {"added", "removed"} <= event.summary.keys():
            return "本次变更摘要不完整，请联系管理员核对"
        return f"与上次完整读取相比，新增 {event.summary['added']} 条，移除 {event.summary['removed']} 条"
    return "与上次完整读取相比，域名记录没有变化"


def public_status(monitor):
    if monitor is None:
        return None
    return {"id": monitor.id, "status": monitor.status, "revision": monitor.revision,
            "baseline": bool(monitor.baseline_fingerprint), "last_checked_at": monitor.last_checked_at,
            "baseline_at": monitor.baseline_at}


def check(owner, monitor_id, *, transport=None):
    monitor = EnterpriseOwnerDnsMonitor.objects.filter(owner=owner, pk=monitor_id).first()
    if monitor is None:
        raise CheckFailure("monitor_not_found")
    captured_revision = monitor.revision
    try:
        previous_records = monitor.record_fingerprints
        if not isinstance(previous_records, list) or any(
                not isinstance(item, str) or not re.fullmatch(r"[0-9a-f]{64}", item)
                for item in previous_records):
            raise CheckFailure("stored_snapshot_invalid")
        zone, token = _configured_credentials()
        zone_fp, current_fp, record_fps = _fetch_complete_snapshot(
            zone, token, monitor.zone_fingerprint, transport,
        )
    except CheckFailure as exc:
        _record_failure(owner, monitor.pk, captured_revision, exc.code)
        raise
    except StoreUnavailable:
        _record_failure(owner, monitor.pk, captured_revision, "vault_unavailable")
        raise CheckFailure("vault_unavailable") from None
    except OSError:
        _record_failure(owner, monitor.pk, captured_revision, "vault_unavailable")
        raise CheckFailure("vault_unavailable") from None

    now = timezone.now()
    zone_changed = False
    outcome = None
    with transaction.atomic():
        latest = EnterpriseOwnerDnsMonitor.objects.select_for_update().filter(owner=owner, pk=monitor.pk).first()
        if latest is None:
            raise CheckFailure("monitor_not_found")
        if latest.revision != captured_revision:
            raise CheckFailure("stale_observation")
        if latest.zone_fingerprint and latest.zone_fingerprint != zone_fp:
            latest.status = "zone_changed"
            latest.revision += 1
            latest.last_checked_at = now
            latest.save(update_fields=["status", "revision", "last_checked_at", "updated_at"])
            zone_changed = True
        else:
            is_baseline = not latest.baseline_fingerprint
            previous_fp = latest.current_fingerprint
            if latest.record_fingerprints != previous_records:
                raise CheckFailure("stored_snapshot_invalid")
            previous_rows = Counter(previous_records)
            current_rows = Counter(record_fps)
            changed = bool(previous_fp and previous_fp != current_fp)
            latest.zone_fingerprint = zone_fp
            latest.current_fingerprint = current_fp
            if is_baseline:
                latest.baseline_fingerprint = current_fp
                latest.baseline_at = now
            latest.record_fingerprints = record_fps
            latest.revision += 1
            latest.status = "ready"
            latest.last_checked_at = now
            latest.save(update_fields=["zone_fingerprint", "current_fingerprint", "baseline_fingerprint",
                                       "baseline_at", "record_fingerprints", "revision", "status",
                                       "last_checked_at", "updated_at"])
            if changed:
                added = sum((current_rows - previous_rows).values())
                removed = sum((previous_rows - current_rows).values())
                EnterpriseOwnerDnsChangeEvent.objects.create(
                    monitor=latest, owner=owner, revision=latest.revision,
                    previous_fingerprint=previous_fp, current_fingerprint=current_fp,
                    summary={"added": added, "removed": removed, "total": len(record_fps)},
                )
            outcome = {"status": "baseline_created" if is_baseline else "changed" if changed else "unchanged",
                       "revision": latest.revision, "record_count": len(record_fps)}
    if zone_changed:
        raise CheckFailure("cloudflare_zone_changed_rebind_required")
    return outcome


def _record_failure(owner, monitor_id, captured_revision, code):
    with transaction.atomic():
        latest = EnterpriseOwnerDnsMonitor.objects.select_for_update().filter(owner=owner, pk=monitor_id).first()
        if latest is None or latest.revision != captured_revision:
            return
        latest.status = "zone_changed" if code == "cloudflare_zone_changed_rebind_required" else "unavailable"
        latest.revision += 1
        latest.last_checked_at = timezone.now()
        latest.save(update_fields=["status", "revision", "last_checked_at", "updated_at"])
