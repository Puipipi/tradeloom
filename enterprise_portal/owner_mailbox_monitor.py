"""Owner-private POP3S counts. Only opt-in sender rules inspect new headers."""
from __future__ import annotations

import ipaddress
import json
import os
import poplib
import re
import socket
import ssl
import threading
import time
import unicodedata
import uuid
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from . import dot_mail, operations
from .models import EnterpriseOwnerMailboxMonitor
from .operations_store import CredentialStore, StoreUnavailable, _protect

MAX_MESSAGES = 2_000
MAX_RESPONSE_BYTES = 32_768
MAX_UIDL_LINE_BYTES = 512
TIMEOUT_SECONDS = 10
MAX_CHECK_SECONDS = 25
MAX_CREDENTIAL_BYTES = 8_192
MAX_DNS_SECONDS = 4
_dns_slots = threading.BoundedSemaphore(4)


class CheckFailure(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _clean_text(value, *, maximum, code):
    if (not isinstance(value, str) or not value or len(value) > maximum
            or any(unicodedata.category(char).startswith("C") for char in value)):
        raise CheckFailure(code)
    return value


@sensitive_variables("value", "host", "username", "password")
def validate_config(value):
    if not isinstance(value, dict) or set(value) != {"host", "port", "username", "password"}:
        raise CheckFailure("mailbox_configuration_invalid")
    host = _clean_text(value["host"].strip(), maximum=253, code="mailbox_configuration_invalid")
    username = _clean_text(value["username"], maximum=320, code="mailbox_configuration_invalid")
    password = _clean_text(value["password"], maximum=4096, code="mailbox_configuration_invalid")
    port = value["port"]
    if type(port) is str and re.fullmatch(r"[0-9]{1,5}", port):
        port = int(port)
    if type(port) is not int or not 1 <= port <= 65535:
        raise CheckFailure("mailbox_configuration_invalid")
    try:
        ascii_host = host.encode("idna").decode("ascii").lower()
        ipaddress.ip_address(ascii_host.strip("[]"))
        is_ip = True
    except ValueError:
        is_ip = False
    except UnicodeError:
        raise CheckFailure("mailbox_configuration_invalid") from None
    if (not re.fullmatch(r"[a-z0-9.-]{1,253}", ascii_host)
            or ascii_host.startswith(".") or ascii_host.endswith(".")
            or ".." in ascii_host or ".." in ascii_host.split(".")
            or (not is_ip and "." not in ascii_host)
            or ascii_host in {"localhost", "local"}
            or ascii_host.endswith((".localhost", ".local", ".internal", ".test", ".invalid", ".onion"))
            or (not is_ip and any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                                  for label in ascii_host.split(".")))):
        raise CheckFailure("mailbox_configuration_invalid")
    return {"host": ascii_host, "port": port, "username": username, "password": password}


def _resolve_public(host, port, timeout=MAX_DNS_SECONDS):
    try:
        direct = ipaddress.ip_address(host.strip("[]"))
        addresses = [str(direct)]
    except ValueError:
        deadline = time.monotonic() + max(0.01, min(timeout, MAX_DNS_SECONDS))
        if not _dns_slots.acquire(timeout=max(0.01, deadline - time.monotonic())):
            raise CheckFailure("mailbox_dns_timeout")
        finished = threading.Event()
        result = {}

        def resolve():
            try:
                result["rows"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except OSError:
                result["error"] = True
            finally:
                finished.set()
                _dns_slots.release()

        threading.Thread(target=resolve, name="owner-mailbox-dns", daemon=True).start()
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not finished.wait(timeout=remaining):
            raise CheckFailure("mailbox_dns_timeout")
        rows = result.get("rows") or []
        if result.get("error"):
            raise CheckFailure("mailbox_dns_unavailable")
        addresses = list(dict.fromkeys(row[4][0] for row in rows))
    if not addresses:
        raise CheckFailure("mailbox_dns_unavailable")
    try:
        if any("%" in item for item in addresses):
            raise CheckFailure("mailbox_dns_invalid")
        parsed = [ipaddress.ip_address(item) for item in addresses]
    except ValueError:
        raise CheckFailure("mailbox_dns_invalid") from None
    if any(not address.is_global for address in parsed):
        raise CheckFailure("mailbox_host_not_public")
    return str(parsed[0])


class _PinnedPOP3SSL(poplib.POP3_SSL):
    """POP3S that pins the validated public address while retaining TLS hostname checks."""
    def __init__(self, host, port, address, *, timeout, context, deadline):
        self._address = address
        self._deadline = deadline
        super().__init__(host, port, timeout=timeout, context=context)

    def _create_socket(self, timeout):
        raw = socket.create_connection((self._address, self.port), timeout)
        try:
            return self.context.wrap_socket(raw, server_hostname=self.host)
        except Exception:
            raw.close()
            raise

    def top(self, which, howmuch):
        if howmuch != 0:
            raise CheckFailure("mailbox_response_invalid")
        self._header_only = True
        try:
            return super().top(which, 0)
        finally:
            self._header_only = False

    def _getline(self):
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise CheckFailure("mailbox_timeout")
        self.sock.settimeout(remaining)
        limit = dot_mail.MAX_HEADER_LINE if getattr(self, "_header_only", False) else MAX_UIDL_LINE_BYTES
        line = self.file.readline(limit + 1)
        if not line or len(line) > limit or not line.endswith(b"\n"):
            raise CheckFailure("mailbox_response_invalid")
        octets = len(line)
        if line[-2:] == b"\r\n":
            return line[:-2], octets
        if line[:1] == b"\r":
            return line[1:-1], octets
        return line[:-1], octets

    def _getlongresp(self):
        """Read multiline responses with strict line, count, byte, and time bounds."""
        resp = self._getresp()
        lines = []
        total = 0
        while True:
            line, octets = self._getline()
            if line == b".":
                break
            if line.startswith(b".."):
                octets -= 1
                line = line[1:]
            total += octets
            if total > MAX_RESPONSE_BYTES:
                raise CheckFailure("mailbox_response_limit")
            if len(lines) >= MAX_MESSAGES:
                raise CheckFailure("mailbox_message_limit")
            lines.append(line)
        return resp, lines, total


@sensitive_variables("config", "client")
def _connect(config, *, pop3_factory=None, resolver=None, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise CheckFailure("mailbox_timeout")
    address = (resolver or _resolve_public)(config["host"], config["port"], min(MAX_DNS_SECONDS, remaining))
    try:
        parsed_address = ipaddress.ip_address(address)
    except ValueError:
        raise CheckFailure("mailbox_dns_invalid") from None
    if not parsed_address.is_global:
        raise CheckFailure("mailbox_host_not_public")
    client = None
    try:
        if pop3_factory is not None:
            client = pop3_factory(config["host"], config["port"], address, TIMEOUT_SECONDS)
            client._deadline = deadline
        else:
            client = _PinnedPOP3SSL(config["host"], config["port"], address,
                                    timeout=min(TIMEOUT_SECONDS, max(0.01, deadline - time.monotonic())),
                                    context=ssl.create_default_context(), deadline=deadline)
        client.user(config["username"])
        client.pass_(config["password"])
        return client
    except Exception:
        if client is not None:
            try:
                client.quit()
            except Exception:
                try:
                    client.close()
                except Exception:
                    pass
        raise CheckFailure("mailbox_connection_failed") from None


def _uidl_digests(client, owner_id, deadline, *, previous=(), senders=(), observations=None):
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CheckFailure("mailbox_timeout")
        client.sock.settimeout(remaining)
        count, _octets = client.stat()
        if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= MAX_MESSAGES:
            raise CheckFailure("mailbox_message_limit")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CheckFailure("mailbox_timeout")
        client.sock.settimeout(remaining)
        _response, lines, octets = client.uidl()
        if (not isinstance(lines, (list, tuple)) or len(lines) > MAX_MESSAGES
                or isinstance(octets, bool) or not isinstance(octets, int)
                or not 0 <= octets <= MAX_RESPONSE_BYTES):
            raise CheckFailure("mailbox_response_limit" if isinstance(octets, int) and octets > MAX_RESPONSE_BYTES
                               else "mailbox_response_invalid")
        pairs = []
        seen_numbers = set()
        seen_uids = set()
        for line in lines:
            if not isinstance(line, bytes) or len(line) > 1024:
                raise CheckFailure("mailbox_response_invalid")
            parts = line.split()
            if len(parts) != 2 or not parts[0].isdigit() or not re.fullmatch(rb"[!-~]{1,256}", parts[1]):
                raise CheckFailure("mailbox_response_invalid")
            number, uid = int(parts[0]), parts[1]
            if number in seen_numbers or uid in seen_uids:
                raise CheckFailure("mailbox_response_invalid")
            seen_numbers.add(number)
            seen_uids.add(uid)
            pairs.append((number, uid))
        if len(pairs) != count or seen_numbers != set(range(1, count + 1)):
            raise CheckFailure("mailbox_snapshot_incomplete")
        keyed = [salted_hmac("tradeloom-owner-mailbox-uid-v1", f"{owner_id}:" + uid.decode("ascii"),
                             secret=settings.SECRET_KEY, algorithm="sha256").hexdigest() for _, uid in pairs]
        if senders:
            indexed = [(number, digest) for (number, _), digest in zip(pairs, keyed)]
            return dot_mail.observe(client, indexed, set(previous), senders, deadline, observations), count
        return sorted(keyed), count
    except CheckFailure:
        raise
    except (OSError, socket.timeout, poplib.error_proto, TypeError, UnicodeError):
        raise CheckFailure("mailbox_snapshot_unavailable") from None


@sensitive_variables("config", "client")
def _snapshot(config, owner_id, *, pop3_factory=None, resolver=None,
              previous=(), senders=(), observations=None):
    deadline = time.monotonic() + MAX_CHECK_SECONDS
    client = _connect(config, pop3_factory=pop3_factory, resolver=resolver, deadline=deadline)
    try:
        return _uidl_digests(client, owner_id, deadline, previous=previous,
                             senders=senders, observations=observations)
    finally:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            try:
                client.close()
            except Exception:
                pass
        else:
            try:
                client.sock.settimeout(remaining)
                client.quit()
            except Exception:
                try:
                    client.close()
                except Exception:
                    pass


def _bundle_path(vault, owner_id, binding_id):
    if type(owner_id) is not int or owner_id <= 0 or not re.fullmatch(r"[0-9a-f]{32}", binding_id or ""):
        raise StoreUnavailable("Invalid mailbox bundle identity")
    path = vault.root / f"owner-mailbox-{owner_id}-{binding_id}.dpapi"
    if path.is_symlink() or (path.exists() and getattr(path.stat(), "st_file_attributes", 0) & 0x400):
        raise StoreUnavailable("Invalid mailbox bundle file")
    return path


@sensitive_variables("config", "payload", "protected")
def _write_bundle(vault, owner_id, binding_id, config):
    payload = json.dumps(validate_config(config), ensure_ascii=True, separators=(",", ":"))
    if len(payload.encode("utf-8")) > MAX_CREDENTIAL_BYTES:
        raise CheckFailure("mailbox_configuration_invalid")
    protected = _protect(payload)
    if CredentialStore._unprotect(protected) != payload:
        raise StoreUnavailable("Mailbox credential protection verification failed")
    path = _bundle_path(vault, owner_id, binding_id)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise StoreUnavailable("Mailbox bundle already exists") from None
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(protected)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        path.unlink(missing_ok=True)
        raise StoreUnavailable("Mailbox bundle write failed") from None
    return path


@sensitive_variables("value", "raw")
def _read_bundle(vault, owner_id, binding_id):
    path = _bundle_path(vault, owner_id, binding_id)
    try:
        with path.open("rb") as stream:
            raw = stream.read(MAX_CREDENTIAL_BYTES * 2 + 1)
        if not raw or len(raw) > MAX_CREDENTIAL_BYTES * 2:
            raise StoreUnavailable("Invalid mailbox bundle")
        value = json.loads(CredentialStore._unprotect(raw))
        return validate_config(value)
    except CheckFailure:
        raise CheckFailure("mailbox_credentials_unavailable") from None
    except (OSError, ValueError, json.JSONDecodeError, StoreUnavailable):
        raise CheckFailure("mailbox_credentials_unavailable") from None


def _delete_bundle(vault, owner_id, binding_id):
    if not binding_id:
        return True
    try:
        path = _bundle_path(vault, owner_id, binding_id)
        path.unlink(missing_ok=True)
        return not path.exists()
    except (OSError, StoreUnavailable):
        # A cleanup failure must not change the monitor's committed binding.
        return False


def _monitor(owner):
    return EnterpriseOwnerMailboxMonitor.objects.filter(owner=owner).first()


def projection(owner):
    return _monitor(owner)


def public_status(monitor):
    if monitor is None:
        return None
    return {"id": monitor.id, "status": monitor.status, "revision": monitor.revision,
            "configured": bool(monitor.binding_id), "message_count": monitor.message_count,
            "new_message_count": monitor.new_message_count,
            "last_checked_at": monitor.last_checked_at, "baseline_at": monitor.baseline_at}


@sensitive_variables("raw_config", "config")
def bind_and_check(owner, raw_config, *, confirm_rebind=False, pop3_factory=None, resolver=None):
    config = validate_config(raw_config)
    monitor = _monitor(owner)
    existing_binding = bool(monitor and monitor.binding_id)
    if existing_binding and not confirm_rebind:
        raise CheckFailure("rebind_confirmation_required")
    if not existing_binding and confirm_rebind:
        raise CheckFailure("stale_observation")
    captured_revision = monitor.revision if monitor else 0
    digests, count = _snapshot(config, owner.pk, pop3_factory=pop3_factory, resolver=resolver)
    new_binding = uuid.uuid4().hex
    old_binding = monitor.binding_id if monitor else ""
    vault = None
    try:
        vault = operations.vault()
        _write_bundle(vault, owner.pk, new_binding, config)
    except CheckFailure:
        raise
    except (StoreUnavailable, OSError):
        if vault is not None:
            _delete_bundle(vault, owner.pk, new_binding)
        raise CheckFailure("vault_unavailable") from None
    except Exception:
        if vault is not None:
            _delete_bundle(vault, owner.pk, new_binding)
        raise CheckFailure("vault_unavailable") from None
    now = timezone.now()
    try:
        with transaction.atomic():
            if monitor is None:
                latest, created = EnterpriseOwnerMailboxMonitor.objects.get_or_create(
                    owner=owner, defaults={"binding_id": new_binding, "uid_fingerprints": digests,
                                           "message_count": count, "new_message_count": 0,
                                           "status": "ready", "revision": 1,
                                           "baseline_at": now, "last_checked_at": now})
                if not created:
                    raise CheckFailure("stale_observation")
            else:
                latest = EnterpriseOwnerMailboxMonitor.objects.select_for_update().filter(
                    owner=owner, pk=monitor.pk).first()
                if latest is None or latest.revision != captured_revision:
                    raise CheckFailure("stale_observation")
                latest.binding_id = new_binding
                latest.uid_fingerprints = digests
                latest.message_count = count
                latest.new_message_count = 0
                latest.status = "ready"
                latest.revision += 1
                latest.baseline_at = now
                latest.last_checked_at = now
                latest.save(update_fields=["binding_id", "uid_fingerprints", "message_count",
                                           "new_message_count", "status", "revision", "baseline_at",
                                           "last_checked_at", "updated_at"])
    except CheckFailure:
        _delete_bundle(vault, owner.pk, new_binding)
        raise
    except Exception:
        # Resolve uncertain transaction outcomes before deleting an immutable bundle.
        try:
            committed = EnterpriseOwnerMailboxMonitor.objects.filter(
                owner=owner, binding_id=new_binding).exists()
            still_old = (not old_binding and not EnterpriseOwnerMailboxMonitor.objects.filter(owner=owner).exists()) or \
                        EnterpriseOwnerMailboxMonitor.objects.filter(owner=owner, binding_id=old_binding).exists()
        except Exception:
            committed, still_old = False, False
        if not committed and still_old:
            _delete_bundle(vault, owner.pk, new_binding)
        raise CheckFailure("mailbox_save_outcome_unknown") from None
    if old_binding:
        transaction.on_commit(lambda: _delete_bundle(vault, owner.pk, old_binding))
    return {"status": "baseline_created" if not old_binding else "rebound_baseline_created",
            "revision": (captured_revision + 1), "message_count": count, "new_message_count": 0}


@sensitive_variables("config", "monitor", "current", "observations", "senders")
def check(owner, monitor_id, *, pop3_factory=None, resolver=None, still_current=None):
    monitor = EnterpriseOwnerMailboxMonitor.objects.filter(owner=owner, pk=monitor_id).first()
    if monitor is None:
        raise CheckFailure("monitor_not_found")
    captured_revision, binding_id = monitor.revision, monitor.binding_id
    if not binding_id:
        raise CheckFailure("mailbox_not_configured")
    try:
        previous = monitor.uid_fingerprints
        if (not isinstance(previous, list) or len(previous) > MAX_MESSAGES or
                any(not isinstance(item, str) or not re.fullmatch(r"[0-9a-f]{64}", item) for item in previous)):
            raise CheckFailure("stored_snapshot_invalid")
        vault = operations.vault()
        config = _read_bundle(vault, owner.pk, binding_id)
        senders = dot_mail.watch(owner, binding_id)
        observations = []
        current, count = _snapshot(config, owner.pk, pop3_factory=pop3_factory, resolver=resolver,
                                   previous=previous, senders=senders, observations=observations)
    except CheckFailure as exc:
        _record_failure(owner, monitor.pk, captured_revision, binding_id)
        raise
    except (StoreUnavailable, OSError):
        _record_failure(owner, monitor.pk, captured_revision, binding_id)
        raise CheckFailure("vault_unavailable") from None
    if len(current) > MAX_MESSAGES:
        raise CheckFailure("mailbox_message_limit")
    new_count = len(set(current) - set(previous))
    now = timezone.now()
    with transaction.atomic():
        latest = EnterpriseOwnerMailboxMonitor.objects.select_for_update().filter(owner=owner, pk=monitor.pk).first()
        if latest is None:
            raise CheckFailure("monitor_not_found")
        if latest.revision != captured_revision or latest.binding_id != binding_id:
            raise CheckFailure("stale_observation")
        if tuple(latest.uid_fingerprints) != tuple(previous) or dot_mail.watch(owner, binding_id) != senders:
            raise CheckFailure("stale_observation")
        if observations:
            # A stale desktop must not consume a watched UID without an alert.
            if still_current is not None and not still_current():
                raise CheckFailure("stale_observation")
            try:
                dot_mail.publish(owner, binding_id, observations)
            except Exception:
                raise CheckFailure("mailbox_snapshot_unavailable") from None
        latest.uid_fingerprints = current
        latest.message_count = count
        latest.new_message_count = new_count
        latest.status = "new_messages" if new_count else "ready"
        latest.revision += 1
        latest.last_checked_at = now
        latest.save(update_fields=["uid_fingerprints", "message_count", "new_message_count", "status",
                                   "revision", "last_checked_at", "updated_at"])
        revision = latest.revision
    return {"status": "new_messages" if new_count else "no_new_messages", "revision": revision,
            "message_count": count, "new_message_count": new_count}


def disconnect(owner, monitor_id, *, expected_revision, expected_binding_id, confirmed):
    """Revoke the exact owner binding without reading its bundle or contacting POP3."""
    if confirmed is not True:
        raise CheckFailure("disconnect_confirmation_required")
    if (type(expected_revision) is not int or expected_revision < 0
            or not isinstance(expected_binding_id, str)
            or (expected_binding_id and not re.fullmatch(r"[0-9a-f]{32}", expected_binding_id))):
        raise CheckFailure("mailbox_disconnect_request_invalid")
    vault = None
    old_binding = ""
    cleanup_state = {"removed": None}
    try:
        with transaction.atomic():
            monitor = EnterpriseOwnerMailboxMonitor.objects.select_for_update().filter(
                owner=owner, pk=monitor_id).first()
            if monitor is None:
                raise CheckFailure("monitor_not_found")
            if not monitor.binding_id:
                return {"status": "already_disconnected", "revision": monitor.revision}
            if (monitor.revision != expected_revision or monitor.binding_id != expected_binding_id):
                raise CheckFailure("stale_observation")
            old_binding = monitor.binding_id
            vault = operations.vault()
            monitor.binding_id = ""
            monitor.uid_fingerprints = []
            monitor.message_count = 0
            monitor.new_message_count = 0
            monitor.status = "disconnect_pending"
            monitor.last_checked_at = None
            monitor.baseline_at = None
            monitor.revision += 1
            monitor.save(update_fields=["binding_id", "uid_fingerprints", "message_count",
                                       "new_message_count", "status", "last_checked_at", "baseline_at",
                                       "revision", "updated_at"])

            def cleanup_after_commit():
                try:
                    removed = _delete_bundle(vault, owner.pk, old_binding)
                except Exception:
                    removed = False
                cleanup_state["removed"] = removed
                try:
                    EnterpriseOwnerMailboxMonitor.objects.filter(
                        owner=owner, pk=monitor.pk, binding_id="",
                    ).update(status="unconfigured" if removed else "cleanup_failed")
                except Exception:
                    # The disconnected pointer remains safe; status stays pending for a later readback.
                    pass

            transaction.on_commit(cleanup_after_commit)
    except CheckFailure:
        raise
    except (StoreUnavailable, OSError):
        raise CheckFailure("vault_unavailable") from None
    except Exception:
        # Keep the bundle when database commit status cannot be proven.
        raise CheckFailure("mailbox_disconnect_outcome_unknown") from None
    if cleanup_state["removed"] is None:
        status = "disconnect_cleanup_pending"
    elif cleanup_state["removed"]:
        status = "disconnected"
    else:
        status = "disconnect_cleanup_unverified"
    return {"status": status, "revision": expected_revision + 1}


def _record_failure(owner, monitor_id, captured_revision, binding_id):
    with transaction.atomic():
        latest = EnterpriseOwnerMailboxMonitor.objects.select_for_update().filter(owner=owner, pk=monitor_id).first()
        if latest is None or latest.revision != captured_revision or latest.binding_id != binding_id:
            return
        latest.status = "unavailable"
        latest.revision += 1
        latest.last_checked_at = timezone.now()
        latest.save(update_fields=["status", "revision", "last_checked_at", "updated_at"])
