"""One-use review of a generated search plan. Never open a result or an image."""
from datetime import timedelta
import hashlib
import json
import os
import secrets
import ssl
from time import monotonic as _clock
import unicodedata
from urllib import request as http
from urllib.parse import unquote, urlencode, urlsplit

from django.contrib.sessions.models import Session
from django.core import signing
from django.http import HttpResponse
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from workbench.prospecting import keywords, pages

from .operations_ai import NoRedirect
from .policy import is_enterprise_owner
from . import prospect_budget
from .prospect_batch import LANGS, REGIONS, public_photo

ENDPOINT = "https://serpapi.com/search.json"
SALT = "enterprise.prospect.public.v1"
MAX_CALLS = 6
TTL = 300
MAX_BYTES = 1024 * 1024


def _key():
    return os.environ.get("TRADELOOM_PROSPECT_SERPAPI_KEY", "").strip()


def _photo_hosts():
    return os.environ.get("TRADELOOM_PROSPECT_PHOTO_HOSTS", "")


def _allowed(calls):
    hosts = {v.strip().lower() for v in _photo_hosts().split(",")}
    return all(public_photo(c["url"]) == c["url"] and urlsplit(c["url"]).hostname in hosts
               for c in calls if "url" in c)


def _calls(plan):
    calls = []
    for region in plan["markets"]:
        country = region.lower()
        market = REGIONS[region]
        for term in plan["terms"]:
            if term["region"] == market and term["engine"] == "Google":
                calls.append(dict(engine="google", gl=country, hl=LANGS[keywords.LANGUAGES.index(term["language"])],
                                  q=term["phrase"]))
        for photo in plan["photos"]:
            calls.append(dict(engine="google_lens", type="visual_matches", country=country,
                              hl=LANGS[keywords.market_name(market)[0]], url=photo))
    return calls


def _slot(request):
    # A separate, expiring session-table entry holds only the latest token digest.
    raw = f"{SALT}:{request.user.pk}:{request.session.session_key}"
    return "plan-" + hashlib.sha256(raw.encode()).hexdigest()[:35]


def review(request, plan):
    if not request.session.session_key or not is_enterprise_owner(request.user):
        return {}
    slot = _slot(request)
    mode, revision = prospect_budget.current(request.user)
    if mode != "metered":
        Session.objects.filter(session_key=slot).delete()
        return {"disabled": True} if plan else {}
    calls = _calls(plan) if plan else []
    if not calls or len(calls) > MAX_CALLS or not _allowed(calls):
        Session.objects.filter(session_key=slot).delete()
        if not calls:
            return {}
        if len(calls) > MAX_CALLS:
            return {"limit": MAX_CALLS, "count": len(calls)}
        return {"blocked": True}
    token = signing.dumps({"nonce": secrets.token_urlsafe(24), "mode": plan["mode"], "calls": calls,
                           "budget_revision": revision},
                          salt=SALT, compress=True)
    Session.objects.update_or_create(session_key=slot, defaults={
        "session_data": pages.digest(token), "expire_date": timezone.now() + timedelta(seconds=TTL)})
    return {"token": token, "calls": calls}


@sensitive_variables()
def _read(call, key):
    target = ENDPOINT + "?" + urlencode({**call, "api_key": key})
    opener = http.build_opener(http.ProxyHandler({}), NoRedirect(), http.HTTPSHandler(context=ssl.create_default_context()))
    with opener.open(http.Request(target, headers={"Accept": "application/json"}), timeout=6) as response:
        raw = response.read(MAX_BYTES + 1)
        if response.status != 200 or len(raw) > MAX_BYTES:
            raise ValueError("Invalid provider response")
    envelope = json.loads(raw.decode("utf-8"))
    field = "organic_results" if call["engine"] == "google" else "visual_matches"
    if (not isinstance(envelope, dict) or "error" in envelope
            or envelope.get("search_metadata", {}).get("status", "Success") != "Success"
            or not isinstance(envelope.get(field), list)):
        raise ValueError("Incomplete response")
    return envelope[field]


@sensitive_variables()
def _result(row, key):
    if not isinstance(row, dict):
        return
    title, url = row.get("title"), row.get("link")
    if not isinstance(title, str) or not isinstance(url, str) or not 1 <= len(title.strip()) <= 250 or len(url) > 1600:
        return
    if (not url.startswith("https://") or "?" in url or "#" in url or key in url or key in unquote(url) or key in title
            or any(unicodedata.category(c).startswith("C") for c in title + url) or not pages.safe_url(url)):
        return
    return {"title": title.strip(), "link": url}


@sensitive_variables()
def _run(values, key):
    groups, log = {}, []
    started = _clock()
    for i, call in enumerate(values["calls"], 1):
        region = call.get("gl") or call["country"]
        item = {"n": i, "market": REGIONS[region.upper()], "call": call, "kept": 0, "omitted": 0}
        log.append(item)
        if _clock() - started >= 25:
            item["status"] = "超过本批时间预算，未请求"
            continue
        try:
            rows = _read(call, key)
        except Exception:
            # Neither provider messages nor exception URLs may cross the response boundary.
            item["status"] = "未取得可核对的响应，可能已计费"
            continue
        item["status"] = "收到回复"
        item["omitted"] = len(rows)
        seen = set()
        for raw in rows[:20]:
            row = _result(raw, key)
            if not row or row["link"] in seen:
                continue
            seen.add(row["link"])
            host = pages.host(row["link"])
            group = groups.setdefault((region, host), {"host": host, "market": item["market"], "sources": []})
            group["sources"].append({**row, "n": i})
            item["kept"] += 1
            item["omitted"] -= 1
    return {"groups": list(groups.values()), "log": log, "mode": values["mode"]}


@sensitive_variables()
def execute(request):
    post = request.POST
    if not request.session.session_key or not is_enterprise_owner(request.user):
        return HttpResponse("无权运行。", status=403)
    if (request.GET or request.FILES or set(post) - {"csrfmiddlewaretoken", "provider-token", "provider-decision",
                                                       "provider-consent"}
            or any(len(v) != 1 for _, v in post.lists()) or post.get("provider-decision") not in ("run", "cancel")):
        return HttpResponse("请单独提交原清单。", status=400)
    run = post["provider-decision"] == "run"
    if run and post.get("provider-consent") != "public_paid_once":
        return HttpResponse("请核对费用与公开范围。", status=403)
    token = post.get("provider-token", "")
    stale = HttpResponse("清单已使用、失效或被替换，请重新生成。", status=409)
    if not token.isascii() or not 1 <= len(token) <= 12000:
        return stale
    try:
        values = signing.loads(token, salt=SALT, max_age=TTL)
    except signing.BadSignature:
        return stale
    # Atomic consume before any paid operation, including a request that times out.
    spent = Session.objects.filter(session_key=_slot(request), expire_date__gt=timezone.now(),
                                   session_data=pages.digest(token)).update(expire_date=timezone.now(), session_data="")
    if not spent:
        return stale
    if not run:
        return {"cancelled": True}
    if not 1 <= len(values["calls"]) <= MAX_CALLS or not _allowed(values["calls"]):
        return HttpResponse("图片域名或批次范围已变，请重新生成。", status=409)
    mode, revision = prospect_budget.current(request.user)
    if mode != "metered" or values.get("budget_revision", 0) != revision:
        return HttpResponse("搜客设置已更改，未请求检索服务。请重新生成清单。", status=409)
    key = _key()
    if not key:
        return HttpResponse("未配置专用检索服务，请返回并使用手动入口。", status=503)
    return _run(values, key)
