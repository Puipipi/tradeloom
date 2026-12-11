"""Manual, owner-private sitemap snapshots with same-origin, pinned public HTTPS reads."""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
import zlib
import xml.etree.ElementTree as ET
from collections import Counter
from urllib.parse import urlsplit, urlunsplit

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from .models import (EnterpriseOwnerSitemapChangeEvent, EnterpriseOwnerSitemapMonitor,
                     EnterpriseOwnerSitemapReview, OwnerSitemapReviewTask)

SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
MAX_DNS_SECONDS = 4
MAX_REQUEST_SECONDS = 6
MAX_CHECK_SECONDS = 30
MAX_ROBOTS_BYTES = 131_072
MAX_COMPRESSED_BYTES = 1_048_576
MAX_XML_BYTES = 4_194_304
MAX_SITEMAPS = 20
MAX_ENTRIES = 5_000
MAX_LOC_LENGTH = 2_048
MAX_LASTMOD_LENGTH = 128
_dns_slots = threading.BoundedSemaphore(4)


class SitemapFailure(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _domain(host):
    if not isinstance(host, str) or not host or len(host) > 253:
        raise SitemapFailure("site_origin_invalid")
    try:
        host = host.removesuffix(".").encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise SitemapFailure("site_origin_invalid") from None
    if ("." not in host or host.endswith((".local", ".localhost", ".internal", ".test", ".invalid", ".onion"))
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                   for label in host.split("."))):
        raise SitemapFailure("site_origin_invalid")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    raise SitemapFailure("site_origin_invalid")


def canonical_origin(value):
    if not isinstance(value, str) or len(value) > 512 or re.search(r"[\s\\\x00-\x1f]", value):
        raise SitemapFailure("site_origin_invalid")
    try:
        parsed = urlsplit(value)
        host = _domain(parsed.hostname or "")
        port = parsed.port
    except (ValueError, UnicodeError):
        raise SitemapFailure("site_origin_invalid") from None
    if (parsed.scheme.lower() != "https" or parsed.username or parsed.password
            or port not in (None, 443) or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise SitemapFailure("site_origin_invalid")
    return f"https://{host}", host


def _same_origin_url(value, origin, *, sitemap_location=False):
    if not isinstance(value, str) or not value or len(value) > MAX_LOC_LENGTH:
        raise SitemapFailure("sitemap_url_invalid")
    if re.search(r"[\s\\\x00-\x1f]", value):
        raise SitemapFailure("sitemap_url_invalid")
    try:
        parsed = urlsplit(value)
        expected = urlsplit(origin)
        host = _domain(parsed.hostname or "")
        port = parsed.port
    except (ValueError, UnicodeError):
        raise SitemapFailure("sitemap_url_invalid") from None
    if (parsed.scheme.lower() != "https" or host != expected.hostname or port not in (None, 443)
            or parsed.username or parsed.password or parsed.fragment):
        raise SitemapFailure("sitemap_cross_origin_refused")
    path = parsed.path or "/"
    if not path.startswith("/") or "//" in path:
        raise SitemapFailure("sitemap_url_invalid")
    return urlunsplit(("https", expected.hostname, path, parsed.query, ""))


def _resolve_public(host, timeout=MAX_DNS_SECONDS):
    dns_deadline = time.monotonic() + max(0.01, timeout)
    if not _dns_slots.acquire(timeout=max(0.01, dns_deadline - time.monotonic())):
        raise SitemapFailure("site_dns_timeout")
    finished = threading.Event()
    result = {}

    def resolve():
        try:
            result["addresses"] = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        except OSError:
            result["error"] = True
        finally:
            finished.set()
            _dns_slots.release()

    threading.Thread(target=resolve, name="owner-sitemap-dns", daemon=True).start()
    remaining = dns_deadline - time.monotonic()
    if remaining <= 0 or not finished.wait(timeout=remaining):
        raise SitemapFailure("site_dns_timeout")
    addresses = result.get("addresses") or []
    unique = []
    seen = set()
    try:
        for family, kind, proto, _, address in addresses:
            ip = ipaddress.ip_address(address[0])
            if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback
                    or ip.is_link_local or ip.is_unspecified):
                raise SitemapFailure("site_not_public")
            key = (family, kind, proto, address)
            if key not in seen:
                seen.add(key)
                unique.append(key)
    except (ValueError, IndexError, TypeError):
        raise SitemapFailure("site_dns_invalid") from None
    if result.get("error") or not unique:
        raise SitemapFailure("site_dns_unavailable")
    # Pin one validated numeric answer for every request in this observation.
    return sorted(unique, key=lambda item: (item[0] != socket.AF_INET, item[3][0]))[0]


def _pinned_https_get(url, host, address, timeout, response_limit, deadline):
    parsed = urlsplit(url)
    connection = http.client.HTTPSConnection(host, 443, timeout=timeout,
                                              context=ssl.create_default_context())

    def connect_pinned(_address, socket_timeout, source_address=None):
        family, kind, proto, sockaddr = address
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(socket_timeout)
            sock.connect(sockaddr)
            return sock
        except OSError:
            sock.close()
            raise

    connection._create_connection = connect_pinned
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    try:
        connection.request("GET", target, headers={
            "Accept": "text/plain, application/xml, text/xml, application/gzip, application/x-gzip, */*;q=0.1",
            "Accept-Encoding": "identity",
            "User-Agent": "TradeLoom/1.0 (owner sitemap status)",
        })
        response = connection.getresponse()
        headers = {key.lower(): value for key, value in response.getheaders()}
        encoding = headers.get("content-encoding", "identity").strip().lower()
        path_is_gzip = parsed.path.lower().endswith(".gz")
        cap = min(response_limit, MAX_COMPRESSED_BYTES if encoding == "gzip" or path_is_gzip
                  else max(MAX_ROBOTS_BYTES, MAX_XML_BYTES))
        length = headers.get("content-length", "")
        if length.isdecimal() and int(length) > cap:
            raise SitemapFailure("sitemap_response_too_large")
        parts = []
        size = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise SitemapFailure("site_check_timeout")
            if connection.sock is not None:
                connection.sock.settimeout(min(MAX_REQUEST_SECONDS, remaining))
            chunk = response.read1(min(65_536, cap + 1 - size))
            if not chunk:
                break
            parts.append(chunk)
            size += len(chunk)
            if size > cap:
                raise SitemapFailure("sitemap_response_too_large")
        body = b"".join(parts)
        return response.status, headers, body, url
    except SitemapFailure:
        raise
    except (OSError, http.client.HTTPException, ssl.SSLError):
        raise SitemapFailure("site_check_timeout" if time.monotonic() >= deadline
                             else "site_fetch_unavailable") from None
    finally:
        connection.close()


def _request(url, origin, host, address, transport, deadline, response_limit):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise SitemapFailure("site_check_timeout")
    timeout = min(MAX_REQUEST_SECONDS, remaining)
    try:
        result = (transport(url, host, address, timeout) if transport else
                  _pinned_https_get(url, host, address, timeout, response_limit, deadline))
    except SitemapFailure:
        raise
    except Exception:
        raise SitemapFailure("site_fetch_unavailable") from None
    if time.monotonic() >= deadline:
        raise SitemapFailure("site_check_timeout")
    if not isinstance(result, tuple) or len(result) != 4:
        raise SitemapFailure("site_response_invalid")
    status, headers, body, final_url = result
    if final_url != url:
        raise SitemapFailure("site_redirect_refused")
    if not isinstance(headers, dict) or not isinstance(body, (bytes, bytearray)):
        raise SitemapFailure("site_response_invalid")
    if len(body) > response_limit:
        raise SitemapFailure("sitemap_response_too_large")
    return status, {str(key).lower(): str(value) for key, value in headers.items()}, bytes(body)


def _bounded_body(url, headers, body, limit):
    encoding = headers.get("content-encoding", "identity").strip().lower()
    is_gzip = encoding == "gzip" or urlsplit(url).path.lower().endswith(".gz")
    if encoding not in ("", "identity", "gzip"):
        raise SitemapFailure("sitemap_encoding_unsupported")
    if is_gzip:
        if len(body) > MAX_COMPRESSED_BYTES:
            raise SitemapFailure("sitemap_response_too_large")
        try:
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
            decoded = decoder.decompress(body, limit + 1)
            if len(decoded) > limit or decoder.unconsumed_tail or not decoder.eof or decoder.unused_data:
                raise SitemapFailure("sitemap_decompression_limit")
            decoded += decoder.flush()
        except (zlib.error, OSError):
            raise SitemapFailure("sitemap_gzip_invalid") from None
        if len(decoded) > limit:
            raise SitemapFailure("sitemap_decompression_limit")
        return decoded
    if len(body) > limit:
        raise SitemapFailure("sitemap_response_too_large")
    return body


def _robots_sitemaps(origin, host, address, transport, deadline):
    robots_url = origin + "/robots.txt"
    status, headers, body = _request(robots_url, origin, host, address, transport, deadline, MAX_ROBOTS_BYTES)
    if status in (404, 410):
        return []
    if status != 200:
        raise SitemapFailure("robots_http_error")
    body = _bounded_body(robots_url, headers, body, MAX_ROBOTS_BYTES)
    try:
        text = body.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        raise SitemapFailure("robots_encoding_invalid") from None
    locations = []
    for line in text.splitlines():
        directive, sep, value = line.partition(":")
        if sep and directive.strip().casefold() == "sitemap":
            if len(locations) >= MAX_SITEMAPS:
                raise SitemapFailure("sitemap_count_limit")
            locations.append(_same_origin_url(value.strip(), origin, sitemap_location=True))
    return list(dict.fromkeys(locations))


def _xml_root(url, origin, host, address, transport, deadline):
    status, headers, body = _request(url, origin, host, address, transport, deadline, MAX_XML_BYTES)
    if status != 200:
        raise SitemapFailure("sitemap_http_error")
    xml = _bounded_body(url, headers, body, MAX_XML_BYTES)
    try:
        text = xml.decode("utf-8-sig", errors="strict")
    except UnicodeDecodeError:
        raise SitemapFailure("sitemap_xml_invalid") from None
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", text, flags=re.IGNORECASE):
        raise SitemapFailure("sitemap_xml_entities_refused")
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError, RecursionError):
        raise SitemapFailure("sitemap_xml_invalid") from None
    return root


def _loc(node):
    value = node.findtext(f"{{{SITEMAP_NS}}}loc")
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > MAX_LOC_LENGTH:
        raise SitemapFailure("sitemap_loc_invalid")
    return value.strip()


def _parse_root(root, origin):
    if root.tag == f"{{{SITEMAP_NS}}}sitemapindex":
        children = [_same_origin_url(_loc(node), origin, sitemap_location=True)
                    for node in root.findall(f"{{{SITEMAP_NS}}}sitemap")]
        if len(children) > MAX_SITEMAPS:
            raise SitemapFailure("sitemap_count_limit")
        return "index", children
    if root.tag != f"{{{SITEMAP_NS}}}urlset":
        raise SitemapFailure("sitemap_root_invalid")
    entries = {}
    for node in root.findall(f"{{{SITEMAP_NS}}}url"):
        loc = _same_origin_url(_loc(node), origin)
        lastmod = node.findtext(f"{{{SITEMAP_NS}}}lastmod") or ""
        lastmod = lastmod.strip()
        if len(lastmod) > MAX_LASTMOD_LENGTH or any(ord(c) < 32 for c in lastmod):
            raise SitemapFailure("sitemap_lastmod_invalid")
        if loc in entries and entries[loc] != lastmod:
            raise SitemapFailure("sitemap_duplicate_entry_conflict")
        entries[loc] = lastmod
        if len(entries) > MAX_ENTRIES:
            raise SitemapFailure("sitemap_entry_limit")
    return "urlset", entries


def _read_entries(origin, host, address, transport, deadline):
    sitemap_urls = _robots_sitemaps(origin, host, address, transport, deadline)
    if not sitemap_urls:
        sitemap_urls = [origin + "/sitemap.xml"]
    if len(sitemap_urls) > MAX_SITEMAPS:
        raise SitemapFailure("sitemap_count_limit")
    entries = {}
    documents = 0
    for sitemap_url in sitemap_urls:
        documents += 1
        if documents > MAX_SITEMAPS:
            raise SitemapFailure("sitemap_count_limit")
        kind, content = _parse_root(_xml_root(sitemap_url, origin, host, address, transport, deadline), origin)
        if kind == "urlset":
            candidates = [content]
        else:
            candidates = []
            for child_url in content:
                documents += 1
                if documents > MAX_SITEMAPS:
                    raise SitemapFailure("sitemap_count_limit")
                child_kind, child_content = _parse_root(
                    _xml_root(child_url, origin, host, address, transport, deadline), origin,
                )
                if child_kind != "urlset":
                    raise SitemapFailure("sitemap_nested_index_refused")
                candidates.append(child_content)
        for candidate in candidates:
            for loc, lastmod in candidate.items():
                if loc in entries and entries[loc] != lastmod:
                    raise SitemapFailure("sitemap_duplicate_entry_conflict")
                entries[loc] = lastmod
                if len(entries) > MAX_ENTRIES:
                    raise SitemapFailure("sitemap_entry_limit")
    return entries, documents


def _digest(owner_id, monitor_id, salt, value):
    scope = f"{owner_id}:{monitor_id}:{value}"
    return salted_hmac(f"tradeloom-owner-sitemap-{salt}-v1", scope,
                       secret=settings.SECRET_KEY, algorithm="sha256").hexdigest()


def _snapshot(owner_id, monitor_id, entries, sitemap_count):
    hashed = []
    for loc, lastmod in entries.items():
        hashed.append({"url": _digest(owner_id, monitor_id, "url", loc),
                       "lastmod": _digest(owner_id, monitor_id, "lastmod", lastmod) if lastmod else ""})
    hashed.sort(key=lambda item: (item["url"], item["lastmod"]))
    encoded = json.dumps(hashed, separators=(",", ":"), sort_keys=True)
    fingerprint = _digest(owner_id, monitor_id, "snapshot", encoded)
    return fingerprint, hashed, len(entries), sitemap_count


def register(owner, site_origin):
    origin, _host = canonical_origin(site_origin)
    existing = EnterpriseOwnerSitemapMonitor.objects.filter(owner=owner).first()
    if existing:
        if existing.site_origin != origin:
            raise SitemapFailure("sitemap_site_changed_rebind_required")
        return existing, False
    return EnterpriseOwnerSitemapMonitor.objects.create(owner=owner, site_origin=origin), True


def projection(owner):
    monitor = EnterpriseOwnerSitemapMonitor.objects.filter(owner=owner).first()
    if not monitor:
        return None, []
    events = list(EnterpriseOwnerSitemapChangeEvent.objects.filter(owner=owner, monitor=monitor)
                  .select_related("owner_review", "review_task")
                  .order_by("-revision")[:20])
    for event in events:
        review = event.owner_review if hasattr(event, "owner_review") else None
        event.review_disposition = review.disposition if review else ""
        task = event.review_task if hasattr(event, "review_task") else None
        event.review_task_state = task.status if task else ""
        event.review_task_id = task.pk if task else ""
        summary = event.summary if isinstance(event.summary, dict) else {}
        event.review_text = ("按实际页面核对相关商品资料" if summary.get("added", 0) or summary.get("modified", 0)
                             else "检查被移除页面的商品链接")
    return monitor, events


def review_task_projection(owner, *, limit=20):
    """Return a bounded oldest-first queue plus recent completed readback for this owner."""
    owned = OwnerSitemapReviewTask.objects.filter(event__owner=owner, event__monitor__owner=owner)
    pending_count = owned.filter(status=OwnerSitemapReviewTask.Status.PENDING).count()
    completed_count = owned.filter(status=OwnerSitemapReviewTask.Status.COMPLETED).count()
    pending = list(owned.filter(status=OwnerSitemapReviewTask.Status.PENDING).select_related("event")
                   .order_by("accepted_at", "id")[:limit])
    completed = list(owned.filter(status=OwnerSitemapReviewTask.Status.COMPLETED).select_related("event")
                     .order_by("-completed_at", "-id")[:limit])
    return {"pending": pending, "completed": completed,
            "pending_count": pending_count, "completed_count": completed_count,
            "pending_more": max(0, pending_count - len(pending)),
            "completed_more": max(0, completed_count - len(completed))}


def _require_sitemap_owner(owner):
    from .policy import is_enterprise_owner

    if not is_enterprise_owner(owner):
        raise SitemapFailure("sitemap_owner_forbidden")


def _event_has_review_work(event):
    summary = event.summary if isinstance(event.summary, dict) else {}
    return any(type(summary.get(key)) is int and summary[key] > 0 for key in ("added", "removed", "modified"))


@transaction.atomic
def accept_review_task(owner, event_id):
    """Owner approval queues one same-owner manual task for the exact immutable event."""
    _require_sitemap_owner(owner)
    event = EnterpriseOwnerSitemapChangeEvent.objects.select_for_update().filter(
        owner=owner, monitor__owner=owner, pk=event_id,
    ).first()
    if event is None:
        raise SitemapFailure("sitemap_event_not_found")
    existing = OwnerSitemapReviewTask.objects.filter(event=event).first()
    if existing is not None:
        return existing, False
    if not _event_has_review_work(event):
        raise SitemapFailure("sitemap_event_not_actionable")
    if EnterpriseOwnerSitemapReview.objects.filter(event=event).exists():
        raise SitemapFailure("sitemap_review_already_recorded")
    try:
        with transaction.atomic():
            task = OwnerSitemapReviewTask.objects.create(event=event)
            EnterpriseOwnerSitemapReview.objects.create(event=event, disposition="reviewed")
    except IntegrityError:
        # A competing acceptance wins both the queue row and review disposition atomically.
        task = OwnerSitemapReviewTask.objects.filter(event=event).first()
        if task is not None:
            return task, False
        if EnterpriseOwnerSitemapReview.objects.filter(event=event).exists():
            raise SitemapFailure("sitemap_review_already_recorded") from None
        raise
    return task, True


@transaction.atomic
def complete_review_task(owner, task_id, note=""):
    """Complete an accepted manual task once; stale replays preserve its first note."""
    _require_sitemap_owner(owner)
    if not isinstance(note, str) or len(note) > 500 or note.strip() != note:
        raise SitemapFailure("sitemap_task_note_invalid")
    task = OwnerSitemapReviewTask.objects.select_for_update().filter(
        event__owner=owner, event__monitor__owner=owner, pk=task_id,
    ).first()
    if task is None:
        raise SitemapFailure("sitemap_task_not_found")
    if task.status == OwnerSitemapReviewTask.Status.COMPLETED:
        return task, False
    task.status = OwnerSitemapReviewTask.Status.COMPLETED
    task.completion_note = note
    task.completed_at = timezone.now()
    task.save(update_fields=["status", "completion_note", "completed_at"])
    return task, True


def public_status(monitor):
    if not monitor:
        return None
    return {"id": monitor.pk, "site_origin": monitor.site_origin, "status": monitor.status,
            "automatic_checks_enabled": monitor.automatic_checks_enabled,
            "revision": monitor.revision, "baseline": bool(monitor.baseline_fingerprint),
            "last_checked_at": monitor.last_checked_at, "baseline_at": monitor.baseline_at}


def set_automatic_checks(owner, monitor_id, enabled, expected_revision):
    if type(enabled) is not bool or type(expected_revision) is not int or expected_revision < 0:
        raise SitemapFailure("sitemap_settings_invalid")
    with transaction.atomic():
        monitor = EnterpriseOwnerSitemapMonitor.objects.select_for_update().filter(
            owner=owner, pk=monitor_id,
        ).first()
        if not monitor:
            raise SitemapFailure("sitemap_monitor_not_found")
        if monitor.revision != expected_revision:
            raise SitemapFailure("sitemap_settings_stale")
        if monitor.automatic_checks_enabled != enabled:
            monitor.automatic_checks_enabled = enabled
            monitor.revision += 1
            monitor.save(update_fields=["automatic_checks_enabled", "revision", "updated_at"])
        return monitor.revision


def rebind(owner, monitor_id, site_origin):
    origin, _host = canonical_origin(site_origin)
    with transaction.atomic():
        monitor = EnterpriseOwnerSitemapMonitor.objects.select_for_update().filter(
            owner=owner, pk=monitor_id,
        ).first()
        if not monitor:
            raise SitemapFailure("sitemap_monitor_not_found")
        monitor.site_origin = origin
        monitor.baseline_fingerprint = ""
        monitor.current_fingerprint = ""
        monitor.entry_hashes = []
        monitor.sitemap_count = 0
        monitor.baseline_at = None
        monitor.status = "registered"
        monitor.automatic_checks_enabled = False
        monitor.revision += 1
        monitor.save(update_fields=["site_origin", "baseline_fingerprint", "current_fingerprint", "entry_hashes",
                                    "sitemap_count", "baseline_at", "status", "automatic_checks_enabled",
                                    "revision", "updated_at"])
        return monitor.revision


def check(owner, monitor_id, *, expected_revision=None, require_automatic=False, transport=None, resolver=None):
    monitor = EnterpriseOwnerSitemapMonitor.objects.filter(owner=owner, pk=monitor_id).first()
    if not monitor:
        raise SitemapFailure("sitemap_monitor_not_found")
    if expected_revision is not None and monitor.revision != expected_revision:
        raise SitemapFailure("stale_observation")
    if require_automatic and not monitor.automatic_checks_enabled:
        raise SitemapFailure("automatic_checks_disabled")
    captured_revision = monitor.revision
    origin, host = canonical_origin(monitor.site_origin)
    deadline = time.monotonic() + MAX_CHECK_SECONDS
    try:
        remain = deadline - time.monotonic()
        if remain <= 0:
            raise SitemapFailure("site_check_timeout")
        address = (resolver or _resolve_public)(host, min(MAX_DNS_SECONDS, remain))
        entries, sitemap_count = _read_entries(origin, host, address, transport, deadline)
        fingerprint, hashes, entry_count, sitemap_count = _snapshot(
            owner.pk, monitor.pk, entries, sitemap_count,
        )
    except SitemapFailure as exc:
        _record_failure(owner, monitor.pk, captured_revision)
        raise
    except Exception:
        _record_failure(owner, monitor.pk, captured_revision)
        raise SitemapFailure("site_check_failed") from None

    now = timezone.now()
    with transaction.atomic():
        latest = EnterpriseOwnerSitemapMonitor.objects.select_for_update().filter(
            owner=owner, pk=monitor.pk,
        ).first()
        if latest is None:
            raise SitemapFailure("sitemap_monitor_not_found")
        if latest.revision != captured_revision:
            raise SitemapFailure("stale_observation")
        first = not latest.baseline_fingerprint
        previous = latest.current_fingerprint
        old_rows = latest.entry_hashes if isinstance(latest.entry_hashes, list) else []
        if len(old_rows) > MAX_ENTRIES or any(not isinstance(row, dict) or set(row) != {"url", "lastmod"}
               or not re.fullmatch(r"[0-9a-f]{64}", row.get("url", ""))
               or row.get("lastmod", "") != "" and not re.fullmatch(r"[0-9a-f]{64}", row.get("lastmod", ""))
               for row in old_rows):
            raise SitemapFailure("stored_snapshot_invalid")
        old_map = {row["url"]: row["lastmod"] for row in old_rows}
        new_map = {row["url"]: row["lastmod"] for row in hashes}
        added = len(set(new_map) - set(old_map))
        removed = len(set(old_map) - set(new_map))
        modified = sum(1 for key in set(old_map) & set(new_map) if old_map[key] != new_map[key])
        changed = bool(previous and previous != fingerprint)
        latest.current_fingerprint = fingerprint
        if first:
            latest.baseline_fingerprint = fingerprint
            latest.baseline_at = now
        latest.entry_hashes = hashes
        latest.sitemap_count = sitemap_count
        latest.revision += 1
        latest.status = "ready"
        latest.last_checked_at = now
        latest.save(update_fields=["current_fingerprint", "baseline_fingerprint", "baseline_at", "entry_hashes",
                                   "sitemap_count", "revision", "status", "last_checked_at", "updated_at"])
        if changed:
            EnterpriseOwnerSitemapChangeEvent.objects.create(
                monitor=latest, owner=owner, revision=latest.revision,
                previous_fingerprint=previous, current_fingerprint=fingerprint,
                summary={"added": added, "removed": removed, "modified": modified,
                         "total": entry_count, "sitemaps": sitemap_count},
            )
        return {"status": "baseline_created" if first else "changed" if changed else "unchanged",
                "revision": latest.revision, "entry_count": entry_count, "sitemap_count": sitemap_count}


def _record_failure(owner, monitor_id, captured_revision):
    with transaction.atomic():
        monitor = EnterpriseOwnerSitemapMonitor.objects.select_for_update().filter(
            owner=owner, pk=monitor_id,
        ).first()
        if monitor is None or monitor.revision != captured_revision:
            return
        monitor.status = "unavailable"
        monitor.revision += 1
        monitor.last_checked_at = timezone.now()
        monitor.save(update_fields=["status", "revision", "last_checked_at", "updated_at"])
