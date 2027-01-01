"""Opt-in POP3 header observation. From is unverified and never grants authority."""
import re
import time
import unicodedata
from base64 import b64decode
from email import policy
from email.parser import BytesHeaderParser

from django.views.decorators.debug import sensitive_variables

MAX_HEADERS = 20
MAX_HEADER_BYTES = 32768
MAX_HEADER_LINE = 1024
MAX_SUBJECT = 120
_BASE64_WORD = re.compile(r"=\?[^?\s]+\?[bB]\?([^?\s]*)\?=")


def watch(owner, binding_id):
    from .models import DotRule
    rules = DotRule.objects.filter(owner=owner, enabled=True, binding_id=binding_id, kind="mail")
    return tuple(sorted({value.strip().lower() for value in rules.values_list("sender", flat=True)
                         if value and value.strip()}))


@sensitive_variables()
def _checked_word(match):
    # The default policy can return undecodable Base64 verbatim, turning
    # damaged payloads into apparent keywords. Keep the other words intact.
    try:
        # Match the email parser's final padding recovery attempt. The
        # original word still goes through the normal charset decoder.
        b64decode(match[1] + "==")
    except ValueError:
        return "〔无法解码〕"
    return match[0]


@sensitive_variables()
def _match(lines, senders):
    if not isinstance(lines, (list, tuple)) or not 0 < len(lines) <= 2000:
        raise ValueError
    total = 0
    for i, line in enumerate(lines):
        if not isinstance(line, bytes) or len(line) > MAX_HEADER_LINE or b"\r" in line or b"\n" in line:
            raise ValueError
        total += len(line) + 2
        if total > MAX_HEADER_BYTES or (not line and i != len(lines) - 1):
            raise ValueError
    if lines[-1] == b"":
        lines = lines[:-1]
    message = BytesHeaderParser(policy=policy.default).parsebytes(b"\r\n".join(lines) + b"\r\n\r\n")
    if message.defects or message.get_payload() or len(message.get_all("From", [])) != 1:
        raise ValueError
    origin = message["From"]
    if origin.defects or not origin.addresses:
        raise ValueError
    if len(origin.addresses) > 1:
        # RFC 5322 §3.6.2 permits joint authorship with exactly one Sender.
        # Watch only a single From, never guess an author from the transmitter.
        transmitters = message.get_all("Sender", [])
        if len(transmitters) != 1 or transmitters[0].defects or len(transmitters[0].addresses) != 1:
            raise ValueError
        return None
    sender = origin.addresses[0].addr_spec.lower()
    if sender not in senders:
        return None
    subjects = [value for name, value in message.raw_items() if name.lower() == "subject"]
    if len(subjects) > 1:
        raise ValueError
    raw = _BASE64_WORD.sub(_checked_word, subjects[0]) if subjects else ""
    subject = str(message.policy.header_fetch_parse("Subject", raw))
    plain = "".join(" " if unicodedata.category(c).startswith("C") else c for c in subject)
    return sender, " ".join(plain.split())[:MAX_SUBJECT]


@sensitive_variables()
def observe(client, indexed, previous, senders, deadline, observations):
    """Consume a bounded prefix only. Any failed TOP invalidates the entire batch."""
    from .owner_mailbox_monitor import CheckFailure
    processed = []
    inspected = 0
    for number, fingerprint in sorted(indexed):
        if fingerprint not in previous:
            if inspected >= MAX_HEADERS:
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CheckFailure("mailbox_timeout")
            try:
                client.sock.settimeout(remaining)
                status, lines, octets = client.top(number, 0)
                if (status.split(maxsplit=1)[0] != b"+OK" or type(octets) is not int
                        or not 0 <= octets <= MAX_HEADER_BYTES):
                    raise ValueError
                match = _match(lines, senders)
            except Exception:
                raise CheckFailure("mailbox_snapshot_unavailable") from None
            if time.monotonic() >= deadline:
                raise CheckFailure("mailbox_timeout")
            if match:
                observations.append((*match, fingerprint))
            inspected += 1
        processed.append(fingerprint)
    return sorted(processed)


@sensitive_variables()
def publish(owner, binding_id, observations):
    if observations:
        from .dot_views import record_mail
        from .models import DotRun
        # The monitor is locked by check(). A paused watch can be replaced
        # with a new rule ID, but a returning UID is still the same event.
        prior = DotRun.objects.filter(
            rule__owner=owner, rule__binding_id=binding_id, rule__kind="mail",
            event__in=[fingerprint for _, _, fingerprint in observations],
        ).values_list("rule__sender", "event")
        seen = {(address.strip().lower(), event) for address, event in prior}
        for sender, subject, fingerprint in observations:
            if (sender, fingerprint) not in seen:
                record_mail(owner, binding_id, sender, subject, fingerprint)
