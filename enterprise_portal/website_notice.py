from django.db.models import Case, F, When
from django.utils import timezone
from .models import WebsiteNotice


def current(*, include_previous=False):
    notice = WebsiteNotice.objects.get(pk=1)
    result = {"text": notice.text, "revision": notice.revision,
              "updated_at": notice.updated_at.isoformat() if notice.updated_at else None}
    if include_previous and notice.previous_text:
        result["previous"] = {"text": notice.previous_text, "revision": notice.previous_revision}
    return result


def notice_text(text, *, allow_withdrawal=False):
    if allow_withdrawal and text == "":
        return ""
    if (not isinstance(text, str) or not text.strip() or len(text) > 500
            or any((ord(c) < 32 and c not in "\r\n\t") or 0xD800 <= ord(c) <= 0xDFFF for c in text)):
        raise ValueError("Invalid notice text")
    return text.strip()


def replace(text, revision):
    text = notice_text(text, allow_withdrawal=True)
    if type(revision) is not int or not 0 <= revision < 2**31 - 1:
        raise ValueError("Invalid notice")
    # Compare-and-swap in one SQL statement: stale writers cannot overwrite a newer notice.
    return WebsiteNotice.objects.filter(pk=1, revision=revision).update(
        previous_text=Case(When(text="", then=F("previous_text")), default=F("text")),
        previous_revision=Case(When(text="", then=F("previous_revision")), default=F("revision")),
        text=text, revision=F("revision") + 1, updated_at=timezone.now()) == 1
