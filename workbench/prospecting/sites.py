"""Operator-supplied prospects and public product references."""

import re

from . import pages, routes


def operator_facts(site):
    """Summarize user-transcribed text without adding official company evidence."""
    result = []
    for note in site.get("notes", []):
        for line in note.splitlines():
            labels = []
            if routes.wholesale_position([line]):
                labels.append("批发销售定位")
            for clause in routes.positive_clauses([line]):
                if re.search(
                    r"we (?:are|operate) (?:a |an )?(?:[a-z]+ ){0,4}(?:manufacturer|factory)|(?:is|as) a manufacturer|our (?:own )?(?:factory|production lines?)|factory providing OEM|自有工厂|自产",
                    clause,
                    re.I,
                ):
                    labels.append("自述生产或经营工厂，可能为上游供应商")
                if re.search(
                    r"we represent (?:brands|manufacturers)|we are (?:an? )?(?:sales|sourcing|buying) agenc|本公司代理",
                    clause,
                    re.I,
                ):
                    labels.append("自述代理业务")
                if re.search(
                    r"open to the public|we sell (?:directly )?to (?:consumers|the public)|our retail (?:shop|store)|面向个人零售",
                    clause,
                    re.I,
                ):
                    labels.append("自述面向个人零售")
                if re.search(
                    r"we (?:are looking to (?:buy|purchase)|want to purchase)|我司求购", clause, re.I
                ):
                    labels.append("自述采购需求")
            for email in re.findall(r"[a-z0-9._+-]+@[a-z0-9.-]+\.[a-z]{2,}", line, re.I):
                if email.split("@")[-1].lower() in site.get("aliases", []):
                    labels.append("同域公开联系邮箱（采购身份待核实）")
            for label in labels:
                result.append(dict(label=label, quote=line, url=site["url"]))
    return result


def same_company(host, aliases):
    return any(host == a or host.endswith("." + a) or a.endswith("." + host) for a in aliases if host and a)


def blocked(search, job):
    return (
        search.site.get("usage") == "reference"
        and job["kind"] not in {"reference", "partners"}
        and same_company(pages.host(job["url"]), search.site.get("aliases", []))
    )


TERM = re.compile(
    r"\b(?:(?:handmade ribbon|handmade|hand tied|christmas|holiday|gift|velvet|satin|organza|grosgrain|wired|decorative|curling|floral|polyester|printed|packaging|wrapping|fabric|cotton|silk|quilt|craft|small)\s+){0,2}(?:ribbons?|bows?|gift wrap|wrapping paper|fabrics?|trimmings?|stationery)\b",
    re.I,
)


def add_terms(search, text, origin):
    _, words, country = routes.criteria(search.mode, text, search.market)
    phrases = list(dict.fromkeys(m[0].casefold() for m in TERM.finditer(words)))
    if not phrases and not origin.startswith("操作员"):
        _, wanted, _ = routes.criteria(search.mode, search.product, search.market)
        tokens = [w for w in wanted.split() if re.fullmatch(r"[a-z]{3,25}", w)]
        if tokens:
            noun = re.escape(tokens[-1].rstrip("s"))
            grounded = re.compile(r"\b([a-z]{3,20}) (" + noun + r"s?)\b", re.I)
            phrases = [
                m[0]
                for m in grounded.finditer(words)
                if m[1]
                not in {"the", "all", "for", "our", "view", "shop", "your", "and", "buy", "more", "with"}
            ]
    if not phrases and origin.startswith("操作员"):
        phrases = [words[:80]] if words else []
    added = False
    for phrase in phrases[:5]:
        item = {"term": phrase, "source": origin}
        if item not in search.site["terms"] and len(search.site["terms"]) < 30:
            search.site["terms"].append(item)
            added = True
    if added:
        for t in routes.seed(search.mode, country):
            if t["kind"] not in {"directory", "brand", "gca", "rep"}:
                continue
            t.update(priority=130, reference_filter=True, reason="用参考产品词筛选公开行业名录")
            key = pages.canonical(t["url"])
            if not any(pages.canonical(j["url"]) == key for j in search.frontier):
                # Re-screen the stored HTML when genuinely new terms arrive.
                if key in search.visited:
                    search.visited.remove(key)
                search.frontier.append(t)


def specific_terms(site):
    for source in ("操作员提供的公开说明", "操作员填写的产品"):
        terms = [
            t["term"] for t in site.get("terms", []) if t["source"] == source and len(t["term"].split()) > 1
        ]
        if terms:
            return terms
    return [
        t["term"]
        for t in site.get("terms", [])
        if not t["source"].startswith("操作员") and len(t["term"].split()) > 1
    ]


def target_fit(site, evidence):
    phrases = specific_terms(site)
    quotes = [f["quote"].lower() for f in evidence if f["kind"] == "product"]
    return not phrases or any(
        all(w.rstrip("s") in quote for w in phrase.split()) for quote in quotes for phrase in phrases
    )


def filter_listings(search, entries):
    if search.mode == "intermediary":
        return entries
    phrases = [x["term"] for x in search.site["terms"]]
    ranked = []
    for entry in entries:
        text = entry.get("descriptor", "").casefold()
        hits = [
            phrase
            for phrase in phrases
            if phrase in text
            or (
                len(phrase.split()) > 1
                and all(re.search(r"\b" + re.escape(w.rstrip("s")) + r"s?\b", text) for w in phrase.split())
            )
        ]
        if hits:
            entry.update(
                priority=95 + min(12, max(map(len, hits))), reason="名录条目含参考产品词 · " + "、".join(hits)
            )
            ranked.append(entry)
    return ranked


PARTNERS = re.compile(
    r"stockists?|where to buy|find (?:a |our )?(?:retailer|dealer)|retail partners?|our retailers|dealer locator",
    re.I,
)
REPS = re.compile(
    r"our (?:sales )?(?:agents|reps|representatives)|sales rep groups|representative locator", re.I
)
INFO = re.compile(
    r"^(?:about(?: us)?|our story|products?|collections?|contact(?: us)?|visit us|our shop|where to find us|shop all)(?:\s*[-|].*)?$",
    re.I,
)
PLATFORMS = re.compile(
    r"(?:^|\.)(?:google|goo|maps|facebook|instagram|linkedin|youtube|twitter|pinterest|tiktok|shopify|wordpress|apple|linktr)\."
)
FOOTER = re.compile(
    r"privacy|terms|website (?:by|design)|powered by|cookies|copyright|web design|directions|view map", re.I
)


def verification_links(page, job):
    for url, name, _ in page["links"]:
        if (
            pages.safe_url(url)
            and pages.host(url) == pages.host(page["url"])
            and INFO.fullmatch(name.strip())
        ):
            yield routes.task(
                url,
                job["kind"],
                143 if re.search(r"about|contact|visit|story", name, re.I) else 102,
                "核实公司、商品或联系资料 · " + name,
                website=job.get("website") or page["url"],
                name=job.get("name") or page["name"] or pages.host(url),
            )


def read_reference(search, page, job):
    host = pages.host(page["url"])
    if host not in search.site["aliases"]:
        search.site["aliases"].append(host)
    if job.get("depth", 0) == 0:
        visible = [line for line in page["lines"] if line != page["title"]]
        search.site["status"] = "已读取" if visible or page["links"] else "未找到可读取的产品文字"
    add_terms(search, " ".join([page["title"], *page["lines"]])[:18000], page["url"])
    partners = PARTNERS if search.mode == "retailer" else REPS
    listing = job["kind"] == "partners" or partners.search(page["title"])
    found = []
    for url, label, n in page["links"]:
        if not pages.safe_url(url) or not label or job.get("depth", 0) >= 3:
            continue
        target = pages.host(url)
        if same_company(target, search.site["aliases"]):
            if partners.search(label):
                found.append(
                    routes.task(url, "partners", 135, "查看参考网站公布的合作公司", source=page["url"])
                )
            elif job["kind"] == "reference" and job.get("depth", 0) == 0 and INFO.fullmatch(label):
                found.append(routes.task(url, "reference", 91, "核实参考网站产品描述", source=page["url"]))
        elif (
            listing
            and "footer_links" in page
            and not PLATFORMS.search(target)
            and not FOOTER.search(label)
            and url not in page.get("footer_links", [])
        ):
            found.append(
                routes.task(
                    url,
                    "shop" if search.mode == "retailer" else "agency",
                    125,
                    "参考网站公布的合作公司，独立核实其业务",
                    source=page["url"],
                    website=url,
                    listing=[routes.fact("listing", label, page["url"])],
                )
            )
    return found[:35]
