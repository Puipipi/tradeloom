"""Persistent, bounded public-HTML frontier and local company-level assessment."""

import json
import re
from time import time
from django.db import connection, transaction
from django.utils import timezone

from workbench.models import ProspectCompany, ProspectPage, ProspectPass, ProspectSearch
from . import german, local_model, pages, routes, sites

BATCH = 5
MAX_VISITS = 75
MAX_QUEUE = 100
DIRECTORIES = {"rep", "brand", "gca", "directory"}


@transaction.atomic
def start(mode, product, market, usage="", url="", notes="", *, owner=None, market_trial=None):
    owner_key = str(owner.pk) if owner is not None else None
    key, words, country = routes.criteria(mode, product, market)
    if market_trial is not None:
        if owner is None or market_trial.owner_id != owner.pk or usage:
            raise ValueError("Market trial searches require the trial owner and a product search.")
        key = pages.digest(f"market-trial:{market_trial.pk}:{mode}")
    frontier = routes.seed(mode, country)
    site = {}
    if usage in {"direct", "reference"}:
        key = pages.digest("|".join((key, usage, pages.canonical(url))))
        site = dict(usage=usage, url=url, aliases=[pages.host(url)], terms=[], notes=[], status="等待读取")
        frontier = [
            routes.task(
                url,
                "reference" if usage == "reference" else ("shop" if mode == "retailer" else "agency"),
                140,
                "读取指定网站的公开页面",
                source=url,
            )
        ]
    search, _ = ProspectSearch.objects.select_for_update().get_or_create(
        criteria=key,
        owner_key=owner_key,
        defaults={"mode": mode, "product": product, "market": market, "frontier": frontier, "site": site,
                  "market_trial": market_trial},
    )
    if usage == "direct" and notes and notes not in search.site["notes"]:
        search.site["notes"].append(notes)
        search.save(update_fields=["site"])
    if usage == "reference":
        sites.add_terms(search, product, "操作员填写的产品")
        if notes and notes not in search.site["notes"]:
            search.site["notes"].append(notes)
            sites.add_terms(search, notes, "操作员提供的公开说明")
            for company in search.companies.all():
                status, reason = routes.assess(mode, company.evidence, words)
                if (
                    mode == "retailer"
                    and status == "匹配"
                    and not sites.target_fit(search.site, company.evidence)
                ):
                    status, reason = "待核实", "官网尚缺参考商品的具体规格证据"
                company.assessment.update(status=status, reason=reason)
                company.save(update_fields=["assessment"])
        search.save(update_fields=["site", "frontier", "visited"])
    return search


def _email_page_clipped(page):
    lines = page["lines"]
    return (len(lines) >= 3000 or len(page["emails"]) >= 30 or len(page.get("org_fields", [])) >= 30
            or len(page["title"]) >= 220 or any(len(line) >= 500 for line in lines))


def _review_emails(evidence, previous_count, website, page):
    """Only a fresh, readable snapshot of the same source can change an email's status."""
    if not page or page.get("access") or not website or pages.host(page["url"]) != pages.host(website):
        return False
    lines = page["lines"]
    if pages.challenge_document(page):
        return False
    # At a parser limit, an omitted address might simply lie past the cut.
    partial = _email_page_clipped(page) or bool(page.get("contact_scope"))
    # inspect emits only the first inline address. An older address can still be second.
    addresses = {value.casefold() for value in page["emails"] + pages.EMAIL.findall(" ".join([page["title"], *lines]))}
    if page.get("contact_scope"):
        addresses.clear()
    addresses.update(v.casefold() for k, v in page.get("org_fields", []) if k == "email")
    if not addresses and not any(line.strip() and line != page["title"] for line in lines):
        return False
    today = timezone.localdate().isoformat()
    updated = False
    for index, item in enumerate(evidence):
        if item["kind"] != "contact" or item["url"] != page["url"]:
            continue
        before = item.copy()
        if item["quote"].casefold() in addresses:
            if index >= previous_count:
                item.setdefault("first_seen_on", today)
            item["last_seen_on"] = today
            item.pop("unconfirmed_on", None)
        elif index < previous_count and not partial:
            item["unconfirmed_on"] = today
        updated |= item != before
    return updated


def _has_contact(evidence):
    return any(f["kind"] in {"contact", "contact_page", "phone"} and not f.get("unconfirmed_on") for f in evidence)


def record_company(search, name, website, identity, facts, changed, *, page=None, cached=True):
    observed_page = page if cached is False else None
    if not facts:
        if not observed_page:
            return
        c = search.companies.filter(identity=pages.digest(identity)).first()
        if not c:
            return
        created = False
    else:
        c, created = ProspectCompany.objects.get_or_create(
            search=search, identity=pages.digest(identity), defaults={"website": website, "name": name[:250]}
        )
    keys = {(f["kind"], f["url"], f["quote"]) for f in c.evidence}
    # Leave room for qualifying evidence on later pages without renumbering existing references.
    supplemental = {"social":8, "product_line":10, "company_intro":2}
    seen = {(f["kind"],f["quote"].casefold()) for f in c.evidence if f["kind"] in supplemental}
    for kind,_ in seen:
        supplemental[kind] -= 1
    fresh = []
    for f in facts:
        key = (f["kind"], f["url"], f["quote"])
        if f["kind"] in supplemental:
            pair = (f["kind"],f["quote"].casefold())
            if pair in seen or supplemental[f["kind"]]<=0:
                continue
            seen.add(pair)
            supplemental[f["kind"]] -= 1
        if key not in keys:
            keys.add(key)
            fresh.append(f.copy())
    previous_count = len(c.evidence)
    c.evidence.extend(fresh[:max(0, 60 - previous_count)])
    reviewed = _review_emails(c.evidence, previous_count, c.website or website, observed_page)
    if not facts and not reviewed:
        return
    if fresh or reviewed:
        if not c.website:
            c.website = website
        c.save(update_fields=["evidence", "website"])
        changed[c.pk] = c
    return c, created


def enqueue(search, new, receipt, depth):
    pending = {pages.canonical(t["url"]): t for t in search.frontier}
    seen = set(search.visited)
    for t in new:
        key = pages.canonical(t["url"])
        if not key or sites.blocked(search, t):
            continue
        if key in seen:
            receipt["duplicates"] += 1
            continue
        if key in pending:
            if t["priority"] > pending[key]["priority"]:
                pending[key].update(t)
            receipt["duplicates"] += 1
            continue
        for phrase, origin_host in search.term_origins.items():
            if pages.host(t["url"]) != origin_host and expansion_pattern(phrase).search(
                t.get("descriptor", "")
            ):
                t.update(priority=120, reason=f"根据较早匹配公司的「{phrase}」核实另一个名录条目")
                receipt.setdefault("expansions", []).append(dict(term=phrase, url=t["url"]))
                break
        if len(pending) >= MAX_QUEUE:
            break
        t["depth"] = depth
        pending[key] = t
    search.frontier = list(pending.values())


class _DeniedDocument(pages.SourceError):
    """A refusal page can arrive with HTTP 200. Do not invent an HTTP error code."""


def _check_access(page):
    # Limit detection to explicit notices at the start of a title or opening line.
    for raw in [page.get("title", ""), *page.get("lines", [])[:3]]:
        if re.match(r"^(?:(?:error\s*)?403\s*[-:|–—]?\s*)?"
                    r"(?:access (?:is )?denied|forbidden(?=$|\s*[:.!|–—-])|you (?:do not|don't) have permission to access"
                    r"|you have been blocked|访问被拒绝|拒绝访问|禁止访问)(?:$|[\s.:!|–—。！：-])",
                    raw.strip(), re.I):
            raise _DeniedDocument("页面明确拒绝访问，已停止读取")


def _attributable_page(page):
    # The parser preserves declarations from individually valid JSON-LD blocks.
    # If another block is broken, those fields are insufficient for company import.
    if page.get("contact_scope") != "incomplete":
        return page
    products = [field for field in page.get("org_fields", []) if field[0] == "product_line"]
    return {**page, "org_fields": products}


def cached_page(url, allowed_hosts=(), recheck=False, *, refresh_from=None):
    identity = pages.digest(pages.canonical(url))
    # Across independent search criteria, only one caller fetches this same URL at once.
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [int(identity[:15], 16)])
            if not cursor.fetchone()[0]:
                raise pages.SourceError("同一公开网页由另一批次读取，将稍后重试")
    hit = ProspectPage.objects.filter(identity=identity).first()
    # Check the shared cache again under the existing per-URL lock.
    if refresh_from is not None and (
        not hit or hit.pk != refresh_from.pk or hit.url != url or hit.content != refresh_from.content
    ):
        raise pages.SourceError("缓存已变化，请重新打开后核对")
    refresh = refresh_from is not None or (
        hit
        and recheck
        and (hit.content.get("access") == "browser_challenge" or pages.challenge_document(hit.content))
    )
    if hit and not refresh:
        if hit.content.get("access") == "browser_challenge":
            raise pages.ChallengeError(hit.content.get("status"), hit.content.get("provider", ""))
        if pages.challenge_document(hit.content):
            raise pages.ChallengeError()
        if allowed_hosts and pages.host(hit.content["url"]) not in allowed_hosts:
            raise pages.SourceError("公司资料页重定向到其他域名")
        _check_access(hit.content)
        return _attributable_page(hit.content), True
    try:
        if refresh_from is not None:
            page = pages.fetch(url, allowed_hosts=allowed_hosts, follow_redirects=False)
        else:
            page = pages.fetch(url, allowed_hosts=allowed_hosts) if allowed_hosts else pages.fetch(url)
    except pages.ChallengeError as exc:
        if refresh_from is not None:
            raise
        ProspectPage.objects.update_or_create(
            identity=identity,
            defaults=dict(
                url=url,
                content={"access": "browser_challenge", "status": exc.status, "provider": exc.provider},
            ),
        )
        raise
    _check_access(page)
    page = _attributable_page(page)
    if refresh_from is not None:
        readable = any(line.strip() and line != page["title"] for line in page["lines"])
        has_email = page["emails"] or any(k == "email" for k, _ in page.get("org_fields", []))
        if page.get("contact_scope"):
            raise pages.SourceError("公司归属不唯一或页面声明不完整，无法核对邮箱")
        if (page["url"] != url or page.get("access") or pages.challenge_document(page)
                or _email_page_clipped(page) or not (readable or has_email)):
            raise pages.SourceError("未能完整读取原页面")
    ProspectPage.objects.update_or_create(identity=identity, defaults={"url": url, "content": page})
    final = pages.digest(pages.canonical(page["url"]))
    if final != identity:
        ProspectPage.objects.get_or_create(identity=final, defaults={"url": page["url"], "content": page})
    return page, False


def email_recheck_target(search):
    """Only the exact, previously read direct page with saved email evidence."""
    site = search.site
    url = site.get("url")
    if (site.get("usage") != "direct" or site.get("status") != "已读取" or not search.owner_key
            or search.market_trial_id or not url or pages.safe_url(url) != url
            or pages.canonical(url) not in search.visited):
        return
    host = pages.host(url)
    if any(v.get("retry_at", {}).get(host, 0) > time() for v in search.yields.values()):
        return
    last = search.passes.order_by("-pk").values_list("pk", flat=True).first()
    hit = ProspectPage.objects.filter(identity=pages.digest(pages.canonical(url)), url=url).first()
    if (not last or not hit or hit.content.get("url") != url or hit.content.get("access")
            or pages.challenge_document(hit.content)):
        return
    company = search.companies.filter(identity=pages.digest(host)).first()
    if (not company or pages.host(company.website) != host
            or not any(f["kind"] == "contact" and f["url"] == url for f in company.evidence)):
        return
    # The form contains only a version. Resolve the owner, page and target again on POST.
    version = pages.digest(json.dumps([search.owner_key, search.pk, last, hit.pk, hit.content,
                                       company.pk, company.evidence], sort_keys=True))
    return version, hit, company


@transaction.atomic
def recheck_email(search_id, *, owner, version):
    search = ProspectSearch.objects.select_for_update().filter(pk=search_id, owner_key=str(owner.pk)).first()
    target = email_recheck_target(search) if search else None
    if not target or version != target[0]:
        return False
    _, hit, company = target
    url = hit.url
    host = pages.host(url)
    receipt = dict(fetched=0, cached=0, duplicates=0, assessed=0, errors=[], steps=[], next="请人工核对邮箱线索")
    try:
        page, cached = cached_page(url, allowed_hosts=(host,), refresh_from=hit)
    except pages.SourceError as exc:
        receipt["errors"].append(f"{url} · {exc} · 保留上次记录")
        delay = exc.delay or (60 if exc.status == 429 else 0)
        if delay:
            source_yield(search, url).setdefault("retry_at", {})[host] = int(time()) + delay + 1
            receipt["next"] = f"请至少等待 {delay} 秒后再手动核对"
    else:
        _, words, country = routes.criteria(search.mode, search.product, search.market)
        job = dict(kind="contact", url=url, name=company.name, website=company.website)
        _, _, facts = routes.inspect(page, job, search.mode, words, country)
        emails = [f for f in facts if f["kind"] == "contact" and f["url"] == url]
        stored = record_company(search, company.name, company.website, host, emails, {}, page=page, cached=cached)
        current = stored[0] if stored else company
        if stored:
            current.assessment["contact"] = _has_contact(current.evidence)
            current.save(update_fields=["assessment"])

        def active(row):
            return {f["quote"] for f in row.evidence
                    if f["kind"] == "contact" and f["url"] == url and not f.get("unconfirmed_on")}

        present = active(current)
        if any(f["quote"] not in present for f in emails):
            outcome = "证据已满，新增邮箱未全部保存，请人工核对原页"
        else:
            outcome = "本页邮箱线索未变" if active(company) == present else "本页邮箱线索有变化"
        receipt["fetched"] = 1
        receipt["steps"].append(dict(url=url, reason="操作员单页核对", outcome=outcome))
    # Consume the version even on failure. Never enqueue, retry, rank or change review decisions here.
    search.save(update_fields=["yields", "updated"])
    ProspectPass.objects.create(search=search, receipt=receipt)
    return True


def ranking(search, job):
    stats = search.yields.get(job.get("source", job["url"]), {})
    # Distinct leads and confirmed results reward continuation. Duplicate-only/empty
    # pages lower the priority and allow competing sources to advance.
    return (
        job["priority"]
        + min(20, stats.get("new", 0) * 2 + stats.get("qualified", 0) * 5)
        - min(24, stats.get("dry", 0) * 7)
    )


def source_yield(search, source):
    return search.yields.setdefault(source, dict(new=0, qualified=0, dry=0))


def expansion_pattern(phrase):
    # A successful “petersham ribbon” result also gives us the discriminating
    # word “petersham”. A directory entry may publish only “petersham trimmings”.
    generic = {
        "ribbon",
        "ribbons",
        "bow",
        "bows",
        "gift",
        "wrap",
        "satin-like",
        "small",
        "packs",
        "and",
        "for",
        "the",
        "with",
    }
    words = [w for w in phrase.split()[:-1] if w not in generic and len(w) >= 4]
    return re.compile(r"\b(?:" + "|".join(re.escape(w) for w in [phrase, *words]) + r")\b", re.I)


def expand_across_companies(search, company_host, terms, receipt):
    for phrase in terms:
        match = expansion_pattern(phrase)
        known = {pages.canonical(t["url"]) for t in search.frontier} | set(search.visited)
        # Revisit parsed multi-company source HTML locally, including previously
        # ineligible listings. Do not fetch either the directory or a duplicate again.
        directory_ids = {
            pages.digest(page_url): root
            for root, stats in search.yields.items()
            for page_url in stats.get("directory_pages", [])
        }
        for source in ProspectPage.objects.filter(identity__in=directory_ids):
            additions = []
            for entry in routes.listing_tasks(source.content, "directory", match):
                key = pages.canonical(entry["url"])
                if (
                    not key
                    or key in known
                    or pages.host(entry["url"]) == company_host
                    or not match.search(entry.get("descriptor", ""))
                ):
                    continue
                entry.update(
                    priority=124,
                    source=directory_ids[source.identity],
                    reason=f"从匹配公司得到「{phrase}」，重查已缓存名录后发现新的公司链接",
                )
                additions.append(entry)
                known.add(key)
                receipt["expansions"].append(dict(term=phrase, url=entry["url"], source=source.url))
                if len(additions) == 3:
                    break
            enqueue(search, additions, receipt, 1)
        for item in search.frontier:
            if (
                pages.host(item["url"]) != company_host
                and item.get("kind") in {"shop", "agency", "profile"}
                and match.search(item.get("descriptor", ""))
                and item["priority"] < 120
            ):
                item.update(
                    priority=120, reason=f"已匹配公司页面出现「{phrase}」，另一家公司在名录中也列出该品类"
                )
                receipt["expansions"].append(dict(term=phrase, url=item["url"]))
                break


def _assess_site(search, words, german_terms, evidence):
    """Use the same product checks for source counts, term expansion and the final result."""
    status, reason = routes.assess(search.mode, evidence, words)
    if status == "匹配" and search.mode == "retailer" and search.site.get("usage") == "reference":
        if not sites.target_fit(search.site, evidence):
            return "待核实", "已发现相关渠道，官网产品证据尚未确认参考商品的具体规格"
    if status == "匹配" and search.mode == "retailer" and search.site.get("usage") == "direct":
        target = {"terms": [{"term": m[0], "source": "操作员填写的产品"} for m in sites.TERM.finditer(words)]}
        if not sites.target_fit(target, evidence) and not (
            german_terms and german.specific_fit(sites.specific_terms(target), evidence)
        ):
            return "待核实", "官网产品证据尚未确认指定商品的具体规格"
    return status, reason


@transaction.atomic
def advance(search_id, *, owner=None, recheck_pass=None):
    search_query = ProspectSearch.objects.select_for_update().filter(pk=search_id)
    owner_key = str(owner.pk) if owner is not None else None
    search_query = search_query.filter(owner_key=owner_key) if owner_key is not None else search_query.filter(owner_key__isnull=True)
    search = search_query.get()
    recheck = recheck_pass is not None
    if recheck:
        last = search.passes.order_by("-pk").first()
        if (
            not last
            or str(last.pk) != str(recheck_pass)
            or search.site.get("usage") not in {"direct", "reference"}
            or "网站要求浏览器验证" not in search.site.get("status", "")
        ):
            return
        url = search.site["url"]
        key = pages.canonical(url)
        search.visited = [v for v in search.visited if v != key]
        search.frontier = [v for v in search.frontier if pages.canonical(v["url"]) != key]
        search.frontier.insert(
            0,
            routes.task(
                url,
                "reference"
                if search.site["usage"] == "reference"
                else ("shop" if search.mode == "retailer" else "agency"),
                150,
                "操作员重新检查指定网站",
                source=url,
            ),
        )
    _, words, country = routes.criteria(search.mode, search.product, search.market)
    german_terms = german.product_pattern(search.product, search.market) if search.site.get("usage") == "direct" else None
    receipt = dict(
        fetched=0, cached=0, duplicates=0, assessed=0, steps=[], errors=[], terms=[], expansions=[], next=""
    )
    changed = {}
    promoted = set()
    deferred = []
    # Retain per-host waits across batches and manual retry of the same search.
    now = int(time())
    waiting = {}
    for stats in search.yields.values():
        for domain,end in list(stats.get("retry_at",{}).items()):
            if end<=now:
                del stats["retry_at"][domain]
            else:
                waiting[domain] = max(waiting.get(domain,0),end)
    new_seen = set(search.visited)
    for _ in range(1 if recheck else BATCH):
        if not search.frontier or (not recheck and len(new_seen) >= MAX_VISITS):
            break
        if not recheck:
            search.frontier.sort(key=lambda t: -ranking(search, t))
        eligible = next((i for i,t in enumerate(search.frontier)
                         if pages.host(t["url"]) not in waiting),None)
        if eligible is None or (recheck and eligible!=0):
            break
        job = search.frontier.pop(eligible)
        source = job.get("source", job["url"])
        stats = source_yield(search, source)
        key = pages.canonical(job["url"])
        if not key or key in new_seen:
            receipt["duplicates"] += 1
            stats["dry"] += 1
            continue
        try:
            same_site_child = job.get("depth", 0) and (
                search.site.get("usage") == "direct" or job["kind"] in {"reference", "partners"}
            )
            allowed_hosts = tuple(search.site["aliases"]) if same_site_child else ()
            page, cached = cached_page(job["url"], allowed_hosts, recheck=recheck)
        except pages.SourceError as exc:
            delay = exc.delay or (60 if exc.status==429 else 0)
            if delay:
                domain = pages.host(job["url"])
                waiting[domain] = int(time()) + delay + 1
                stats.setdefault("retry_at",{})[domain] = waiting[domain]
            if search.site and key == pages.canonical(search.site["url"]):
                search.site["status"] = str(exc)
                if (recheck and not delay) or exc.status in {401, 403} or isinstance(exc, (pages.ChallengeError, _DeniedDocument)):
                    receipt["errors"].append(f"{job['url']} · {exc}")
                    continue
            if isinstance(exc, (pages.ChallengeError, _DeniedDocument)) or exc.status in (401,403,404,410):
                receipt["errors"].append(f"{job['url']} · {exc}")
                search.visited.append(key)
                new_seen.add(key)
                continue
            stats["dry"] += 1
            job["attempts"] = job.get("attempts", 0) + 1
            job["priority"] = 10
            receipt["errors"].append(f"{job['url']} · {exc}（第 {job['attempts']} 次）")
            if job["attempts"] < 2:
                deferred.append(job)
            else:
                receipt.setdefault("retry_urls", []).append(job)
            continue
        receipt["cached" if cached else "fetched"] += 1
        new_seen.update((key, pages.canonical(page["url"])))
        search.visited = sorted(new_seen)
        kind = job["kind"]
        depth = job.get("depth", 0)
        step = dict(url=page["url"], source=source, reason=job["reason"], kind=kind, cache=cached)
        receipt["steps"].append(step)
        if kind in {"reference", "partners"}:
            tasks = sites.read_reference(search, page, job)
            enqueue(search, tasks, receipt, depth + 1)
            step["outcome"] = f"提取参考信息，找到 {len(tasks)} 个后续入口"
            continue
        if sites.blocked(search, dict(url=page["url"], kind=kind)):
            step["outcome"] = "参考公司自身，跳过"
            continue
        if search.site.get("usage") == "direct" and depth == 0:
            readable = any(line != page["title"] for line in page["lines"])
            search.site["status"] = ("已读取" if readable or page["links"] or page.get("org_fields") else
                                     "已读取网页，但没有可提取的正文或入口。可补充官网公开说明，不能据此判断没有业务。")
            if pages.host(page["url"]) not in search.site["aliases"]:
                search.site["aliases"].append(pages.host(page["url"]))
        if kind in DIRECTORIES:
            stats["kind"] = kind
            if kind == "directory" and key not in stats.setdefault("directory_pages", []):
                stats["directory_pages"].append(key)
            next_tasks = list(
                routes.listing_tasks(
                    page,
                    kind,
                    expansion_pattern(job["query_term"])
                    if job.get("query_term")
                    else routes.exact_pattern(words),
                )
            )
            if job.get("reference_filter"):
                next_tasks = sites.filter_listings(search, next_tasks)
            for link, label, _ in page["links"]:
                if pages.host(link) == pages.host(page["url"]) and re.fullmatch(
                    r"next(?: page)?|下一页|›|→", label, re.I
                ):
                    next_tasks.append(routes.task(link, kind, 77, "继续该名录公布的下一页"))
            for t in next_tasks:
                t["source"] = source
                if not sites.blocked(search, t) and t.get("listing") and kind in {"brand", "gca", "rep"}:
                    created = record_company(
                        search,
                        t["name"],
                        t.get("website", ""),
                        pages.host(t["website"]) if t.get("website") else pages.canonical(t["url"]),
                        t["listing"],
                        changed,
                    )
                    stats["new"] += int(bool(created and created[1]))
            step["outcome"] = (
                f"找到 {len({pages.canonical(t['url']) for t in next_tasks})} 个公开入口"
                if next_tasks
                else "该来源没有可读取的公司链接，切换其他来源"
            )
            before = len(search.frontier)
            enqueue(search, sorted(next_tasks, key=lambda task: -task["priority"]), receipt, depth + 1)
            if len(search.frontier) == before:
                stats["dry"] += 1
            continue
        name, website, facts = routes.inspect(page, job, search.mode, words, country)
        if german_terms and not any(f["kind"] == "exclude" for f in facts):
            facts = german.review(page, search.mode, german_terms, facts)
        identity = pages.host(website) if website else pages.canonical(page["url"])
        if kind == "profile":
            old = search.companies.filter(identity=pages.digest(pages.canonical(job["url"]))).first()
            if old and website:
                existing = search.companies.filter(identity=pages.digest(identity)).first()
                if existing and existing.pk != old.pk:
                    facts = old.evidence + facts
                    changed.pop(old.pk, None)
                    old.delete()
                else:
                    old.identity = pages.digest(identity)
                    old.name = name
                    old.website = website
                    old.save(update_fields=["identity", "name", "website"])
        stored = record_company(
            search, name, website, identity, facts, changed, page=page, cached=cached
        )
        combined = stored[0].evidence if stored else facts
        qualified = _assess_site(search, words, german_terms, combined)[0] == "匹配"
        if stored and stored[1]:
            stats["new"] += 1
        if (
            qualified
            and stored
            and stored[0].assessment.get("status") != "匹配"
            and stored[0].pk not in promoted
        ):
            promoted.add(stored[0].pk)
            stats["qualified"] += 1
        elif not qualified and not (stored and stored[1]):
            stats["dry"] += 1
        if any(f["kind"] == "exclude" for f in facts):
            step["outcome"] = "上游、招聘或无关来源，停止沿该页扩展"
            continue
        next_tasks, new_terms = routes.followups(
            page, job, name, website, search.mode, words, search.terms, combined, depth, qualified
        )
        if search.site.get("usage") == "direct" and depth < 2:
            next_tasks = [
                t for t in next_tasks if not t.get("url", "").split("?", 1)[-1].startswith(("q=", "s="))
            ]
            if not page.get("contact_scope"):
                next_tasks.extend(sites.verification_links(page, job))
            if german_terms:
                next_tasks.extend(german.site_links(page, german_terms, name, website))
        for t in next_tasks:
            t["source"] = source
        expand_across_companies(search, pages.host(website), new_terms, receipt)
        search.term_origins.update({t: pages.host(website) for t in new_terms})
        search.terms += new_terms
        receipt["terms"] += new_terms
        before = len(search.frontier)
        enqueue(search, sorted(next_tasks, key=lambda t: -t["priority"])[:18], receipt, depth + 1)
        step["outcome"] = f"新增 {len(search.frontier) - before} 条可继续的链接"
    search.frontier += deferred
    if waiting:
        receipt["waits"] = [{"domain":domain, "seconds":max(0,end-int(time()))}
                            for domain,end in sorted(waiting.items())]
    companies = list(changed.values())
    for c in companies:
        status, reason = _assess_site(search, words, german_terms, c.evidence)
        c.assessment = {
            "status": status,
            "reason": reason,
            "contact": _has_contact(c.evidence),
        }
    search.frontier.sort(key=lambda t: -ranking(search, t))
    margin, next_index, model_note = {}, None, "无新增公司证据，未重复评估"
    if companies:
        use_model = True
        if owner is not None:
            from enterprise_portal.prospect_budget import current
            use_model = current(owner)[0] != "rules"
        if use_model:
            margin, next_index, model_note = local_model.assess(companies, search.frontier)
        else:
            model_note = "按搜客设置使用本地规则，未调用本机模型"
    for c in companies:
        if c.pk in margin:
            c.assessment["model"] = margin[c.pk]
        c.save(update_fields=["assessment"])
    if next_index is not None:
        selected = search.frontier.pop(next_index)
        selected["priority"] = 100
        selected["reason"] = "本机模型推荐已有证据链接 · " + selected["reason"]
        search.frontier.insert(0, selected)
    receipt.update(
        assessed=len(companies), model=model_note, sources={k: dict(v) for k, v in search.yields.items()}
    )
    if len(new_seen) >= MAX_VISITS:
        receipt["next"] = "已达到该条件的 75 页上限"
    elif search.frontier and all(pages.host(t["url"]) in waiting for t in search.frontier):
        receipt["next"] = "剩余站点正在等待，请到时再点继续下一批"
    elif search.frontier:
        ready = next(t for t in search.frontier if pages.host(t["url"]) not in waiting)
        receipt["next"] = ready["reason"]
        selected_stats = search.yields.get(ready.get("source", ""), {})
        if selected_stats:
            receipt["next"] += (
                f"（该来源累计新增 {selected_stats['new']} 家、匹配 {selected_stats['qualified']} 家、低产或重复 {selected_stats['dry']} 次）"
            )
        receipt["next_url"] = ready["url"]
    elif german_terms:
        receipt["next"] = "指定网站暂无可继续的入口，未执行全网搜索"
    else:
        receipt["next"] = (
            "公开路径已耗尽" if routes.seed(search.mode, country) else "该市场暂无已接入的公开来源"
        )
    search.save(update_fields=["site", "frontier", "yields", "terms", "term_origins", "visited", "updated"])
    return ProspectPass.objects.create(search=search, receipt=receipt)


@transaction.atomic
def retry(search_id, *, owner=None):
    search_query = ProspectSearch.objects.select_for_update().filter(pk=search_id)
    owner_key = str(owner.pk) if owner is not None else None
    search_query = search_query.filter(owner_key=owner_key) if owner_key is not None else search_query.filter(owner_key__isnull=True)
    search = search_query.get()
    restored = []
    for run in search.passes.order_by("-pk"):
        jobs = run.receipt.get("retry_urls", [])
        if jobs and not run.receipt.get("retried"):
            restored.extend(dict(job, attempts=0) for job in jobs)
            run.receipt["retried"] = True
            run.save(update_fields=["receipt"])
    enqueue(search, restored, {"duplicates": 0}, 0)
    search.save(update_fields=["frontier", "updated"])
