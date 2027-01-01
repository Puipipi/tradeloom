"""One transient success notice per fixed, caller-defined action and session."""
from time import time
from urllib.parse import urljoin
from uuid import uuid4

from django.http import HttpResponseRedirect
from django.utils.http import url_has_allowed_host_and_scheme


_MAX_AGE = 120


def confirmed_redirect(request, url, *, key):
    """Call after a successful write with a constant key and local app URL."""
    if "\\" in url or not url_has_allowed_host_and_scheme(url, allowed_hosts=set()):
        raise ValueError("Expected a local application URL")
    target, anchor, fragment = urljoin(request.path, url).partition("#")
    if not target.startswith("/") or target.startswith("//"):
        raise ValueError("Expected a local application path")
    if request.method != "POST" or not request.user.is_authenticated:
        return HttpResponseRedirect(url)
    separator = "&" if "?" in target else "?"
    response = HttpResponseRedirect(f"{target}{separator}save_receipt={uuid4().hex}{anchor}{fragment}")
    # Fragments stay in the browser and are never sent back to Django.
    request.session["save_confirmation:" + key] = [
        str(request.user.pk), time(), response.url.partition("#")[0]]
    return response


def consume_confirmation(request, *, key):
    """Call from the authorized destination view after its error checks."""
    if request.method != "GET" or not request.user.is_authenticated:
        return False
    slot = "save_confirmation:" + key
    pending = request.session.get(slot)
    if not isinstance(pending, list) or len(pending) != 3:
        return False
    owner, issued, target = pending
    if not isinstance(issued, (int, float)) or not 0 <= time() - issued <= _MAX_AGE:
        request.session.pop(slot)
        return False
    if owner != str(request.user.pk) or target != request.get_full_path():
        return False
    request.session.pop(slot)
    return True
