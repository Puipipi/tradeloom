"""Deterministic source routes and evaluation of source-backed company facts."""

import re
from urllib.parse import urlsplit, parse_qsl, urlencode, urlunsplit

from . import keywords
from .pages import EMAIL, digest, host, safe_url, public_field, social_profile

REP = "https://therepexchange.com/directory/rep-groups"
BRAND = "https://wholesale.upwithpaper.com/resources/sales-rep-groups/"
GCA = "https://www.gca.cards/service/sales-agent/"
US_SHOPS = "https://www.inngathering.com/free-stuff/the-q-list/"
UK_SHOPS = "https://www.020.co.uk/g/gift-wrap-and-ribbon/london.shtml"
US_STORE = "https://www.carolinapottery.com/ribbon-crafts"
UK_STORE = "https://www.penny-black.co.uk/collections/wrap-pack"
# Only these keyword markets have configured public sources and territory rules.
COUNTRIES = {"United States": "US", "United Kingdom": "GB", "Canada": "CA"}
TRANSLATE = {
    "带铁丝边的": "wired",
    "丝绒": "velvet",
    "手绑礼品蝴蝶结": "hand tied gift bows",
    "蝴蝶结": "gift bows",
    "彩带": "ribbon",
    "丝带": "ribbon",
    "缎带": "satin ribbon",
    "小包装": "small packs",
    "分装": "small packs",
    "礼品包装": "gift wrap",
}
SEEDS = {
    ("intermediary", "US"): [(BRAND, "brand"), (REP, "rep")],
    ("intermediary", "CA"): [(REP, "rep"), ("https://wesagency.ca/", "agency")],
    ("intermediary", "GB"): [(GCA, "gca"), ("https://lvfleet.co.uk/", "agency")],
    ("retailer", "US"): [(US_SHOPS, "directory"), (US_STORE, "shop")],
    ("retailer", "CA"): [("https://shop.thepaperplace.ca/collections/holiday-gift-wrapping", "shop")],
    ("retailer", "GB"): [(UK_SHOPS, "directory"), (UK_STORE, "shop")],
}
AGENT = re.compile(
    r"\b(?:(?:buying|sourcing|purchasing) (?:agent|agenc)|sales (?:agent|agenc|rep)|rep(?:resentative)? groups?|manufacturers?['’]? rep|represent(?:ing|s)? (?:our|manufacturers|brands)|brands we represent)",
    re.I,
)
BUYERS = re.compile(
    r"\b(?:retailers?|retail buyers?|retail partners?|independent stores?|gift shops?|stock our brands|retail customers?)\b",
    re.I,
)
SECTOR = re.compile(
    r"gift(?:ware| wrapping| packaging| lines?| brands?| and home|s)?|greeting cards?|stationery|craft supplies",
    re.I,
)
RETAIL = re.compile(
    r"add to (?:cart|bag|basket)|in.store pickup|click (?:and|&) collect|visit (?:our|us) in.store|shop online or visit|shop online for curbside|our (?:retail )?store|buy online|home delivery|sold individually",
    re.I,
)
PACK = re.compile(
    r"\b(?:pack of [1-9](?:\s|$)|[1-9][ -](?:pack|piece)|single pack|gift bows?\b|stick.on bows?|"
    r"(?:[1-9]|10)\s*(?:m\b|metres?\b|yards?\b).{0,20}ribbon|ribbon.{0,20}\b(?:[1-9]|10)\s*(?:m\b|metres?\b|yards?\b))",
    re.I,
)
B2B = re.compile(
    r"minimum order|\bMOQ\b|trade account required|wholesale account required|wholesale (?:distributor|supplier|manufacturer)|"
    r"must (?:have|open) a trade account|trade customers only|bulk purchases only",
    re.I,
)
INDIVIDUAL = re.compile(
    r"sold individually|retail (?:customers|sales)|individual shoppers|open to the public|our retail store|wholesale and retail|"
    r"home delivery|in.store pickup|click (?:and|&) collect|consumer sales",
    re.I,
)
TRADE_ONLY = re.compile(
    r"\b(?:wholesale only|trade only|trade accounts only|exclusively wholesale|not (?:open|available) to the public)\b",
    re.I,
)
JOBS = re.compile(
    r"sales (?:agents?|reps?) wanted|career opportunit|job opening|seeking sales agents|we are recruiting",
    re.I,
)
GEO = {
    "US": re.compile(
        r"\b(?:NC|SC|NY|CA|GA|TX|WA)\s*:\s*\d{3}[- (]|united states|\bUSA\b|\b(?:Ohio|Illinois|Michigan|Texas|California|Oregon|Washington|North Carolina|South Carolina|Georgia|New York)\b|\b(?:NC|SC|NY|CA|GA|TX|WA)\s*[:,]?\s*\d{5}\b",
        re.I,
    ),
    "GB": re.compile(r"united kingdom|\bUK\b|Scotland|Glasgow|England|London|Wales", re.I),
    "CA": re.compile(r"Canada|Ontario|Québec|Quebec|British Columbia", re.I),
}
BAD_PATH = re.compile(
    r"/(?:blogs?|articles?|jobs?|careers?|privacy|policies|terms|login|wishlist|returns|shipping-policy)(?:/|$)",
    re.I,
)


CONTACT_LABEL = re.compile(
    r"contact(?: us| sales|ez-nous|o|os)?|get in touch|nous contacter|contáctanos|contáctenos|"
    r"kontakt(?:ieren sie uns)?|contatti|contattaci|contato|fale conosco|neem contact op|"
    r"联系我们|联系销售|聯絡我們|聯繫我們|お問い合わせ|お問合せ|문의하기|контакты|اتصل بنا",
    re.I,
)


def business_link(official, url):
    return bool(safe_url(url) and host(official)==host(url) and not BAD_PATH.search(urlsplit(url).path))


def contact_label(label):
    label = label.strip(" \t→›»!！").casefold()
    # The page reader may concatenate aria-label/title and the visible caption.
    half = len(label)//2
    if label[half:half+1]==" " and label[:half]==label[half+1:]:
        label = label[:half]
    return bool(CONTACT_LABEL.fullmatch(label))


def criteria(mode, product, market):
    words = product.casefold()
    for cn, en in TRANSLATE.items():
        words = words.replace(cn, " " + en + " ")
    words = " ".join(re.findall(r"[\w]+", words))
    _, name = keywords.market_name(market)
    country = COUNTRIES.get(name, market.strip().casefold())
    return digest("|".join((mode, words, country))), words, country


def task(url, kind, priority, reason, **data):
    return dict(url=url, kind=kind, priority=priority, reason=reason, **data)


def seed(mode, country):
    return [
        task(url, kind, 90 - i, "从目标市场的公开行业名录或相关商品分类开始")
        for i, (url, kind) in enumerate(SEEDS.get((mode, country), []))
    ]


def exact_pattern(words):
    tokens = [
        w
        for w in words.split()
        if w not in {"gift", "for", "and", "or", "small", "packs", "pack", "retail", "finished"}
    ]
    focus = [w for w in tokens if w.removesuffix("s") in {"ribbon", "bow"}]
    # Outside the ribbon/bow family a shared qualifier is not product evidence.
    terms = focus or ([" ".join(tokens)] if tokens else [])
    return re.compile(
        "|".join(r"(?<![a-z])" + re.escape(t.removesuffix("s")) + r"s?(?![a-z])" for t in terms) or "(?!)",
        re.I,
    )


def positive_clauses(lines):
    for line in lines:
        for clause in re.split(r"[;；。!?！？]|\b(?:but|however)\b|但是|但(?=我)", line, flags=re.I):
            if not re.search(
                r"\b(?:no|not|never|without|cannot|isn't|aren't|don't|doesn't)\b|不|非|没有|并未",
                clause,
                re.I,
            ):
                yield clause.strip()


# A refusal is not a positive product, pack, sector or coverage claim.
# Keep unrelated qualifiers such as "no minimum order" and "without wire".
DENIED_OFFER = re.compile(
    r"\b(?:(?:not|never|no longer|cannot|can['’]t|don['’]t|doesn['’]t)\s+(?:currently\s+)?"
    r"(?:sell|stock|carry|offer|supply|represent|distribute|ship|deliver|serve|cover|"
    r"available|sold|supplied|stocked|represented|shipped|delivered|covered)"
    r"|no (?:shipping|delivery|deliveries|sales) to)\b",
    re.I,
)


def scope_clauses(lines):
    for line in lines:
        if not DENIED_OFFER.search(line):
            yield line
            continue
        # "and we ..." starts another claim. Plain "and" can join two refused products.
        for clause in re.split(
            r"(?<=\.)\s+|[;；。!?！？]|\b(?:but|however|and(?=\s+we\b))\b", line, flags=re.I
        ):
            if not DENIED_OFFER.search(clause):
                yield clause.strip()


WHOLESALE = re.compile(
    r"\bwholesale (?:ribbons?|suppliers?|products?|sales|only|and retail)\b|批发(?:丝带|彩带|销售|供货)", re.I
)


def wholesale_position(lines):
    for clause in positive_clauses(lines):
        if WHOLESALE.search(clause) and not re.search(
            r"looking for|seeking|list of|directory|search for|where to find|find (?:a |our )?wholesale|寻找|求购|名录",
            clause,
            re.I,
        ):
            return clause
    return ""


def first(lines, pattern):
    return next((line for line in lines if pattern.search(line)), "")


def fact(kind, quote, url):
    return dict(kind=kind, quote=quote[:400], url=url)


def listing_tasks(page, kind, pattern):
    url = page["url"]
    if kind == "brand":
        groups = [h for h in page["headings"] if h[0] == "h3"]
        for i, (_, name, start) in enumerate(groups):
            end = groups[i + 1][2] if i + 1 < len(groups) else len(page["lines"])
            territory = next((h[1] for h in reversed(page["headings"]) if h[0] == "h5" and h[2] < start), "")
            links = [(u, t) for u, t, n in page["links"] if start <= n < end]
            official = next((u for u, t in links if t.casefold() == "visit site" and safe_url(u)), "")
            if not official:
                continue
            proofs = (
                [fact("role", f"{page['title']} · {name}", url), fact("territory", territory, url)]
                if territory
                else [fact("role", name, url)]
            )
            for address, label in links:
                if (
                    address.lower().startswith("mailto:")
                    and EMAIL.fullmatch(address[7:])
                    and address[7:].split("@")[-1].lower() == host(official)
                ):
                    proofs.append(fact("contact", address[7:], url))
            yield task(
                official,
                "agency",
                80,
                "品牌名录列出了该区域代理及其官网",
                name=name,
                website=official,
                listing=proofs,
            )
    elif kind in {"gca", "rep"}:
        for u, t, _ in page["links"]:
            path = urlsplit(u).path
            if host(u) == host(url) and (
                (kind == "gca" and re.fullmatch(r"/directory/[\w-]+/?", path))
                or (kind == "rep" and re.fullmatch(r"/directory/rep-groups/[\w-]+/[\w-]+/?", path))
            ):
                yield task(
                    u,
                    "profile",
                    80,
                    "读取行业名录中独立公司的公开档案",
                    name=path.strip("/").split("/")[-1].replace("-", " "),
                    listing=[fact("role", "Sales Agent" if kind == "gca" else "Rep group", url)],
                )
    else:
        for u, t, n in page["links"]:
            if host(url) == "020.co.uk":
                if host(u) != "020.co.uk":
                    continue
                parts = urlsplit(u)
                if parts.path == "/cgi-bin/redirect3.cgi":
                    u = dict(parse_qsl(parts.query)).get("url", "")
                else:
                    wrapped = re.fullmatch(r"/london/\d+/(https?://.+)", parts.path)
                    if not wrapped:
                        continue
                    u = wrapped[1]
            local_text = " ".join(page["lines"][max(0, n - 1) : n + 3])
            if host(url) == host(US_SHOPS):
                local_text = page["lines"][n] if n < len(page["lines"]) else t
            if (
                not safe_url(u)
                or host(u) == host(url)
                or not t
                or not (
                    pattern.search(t + " " + local_text)
                    or re.search(
                        r"gift shop|stationery|craft store|ribbon|haberdashery|paper shop",
                        t + " " + local_text,
                        re.I,
                    )
                )
            ):
                continue
            if any(
                v in host(u)
                for v in (
                    "facebook.",
                    "instagram.",
                    "google.",
                    "pinterest.",
                    "youtube.",
                    "twitter.",
                    "etsy.",
                    "amazon.",
                    "ebay.",
                    "linkedin.",
                )
            ):
                continue
            yield task(
                u,
                "shop",
                85 if pattern.search(t) else 80 if pattern.search(local_text) else 64,
                "从名录的相关产品条目核实商家官网",
                name=t,
                website=u,
                descriptor=t + " " + local_text[:380],
                listing=[fact("listing", t, url)],
            )


def inspect(page, job, mode, words, country):
    url = page["url"]
    lines = [page["title"], *page["lines"]]
    pattern = exact_pattern(words)
    company = job.get("name") or page["name"] or host(url)
    official = job.get("website") or ("" if job["kind"] == "profile" else url)
    facts = list(job.get("listing", []))
    if (
        job.get("website")
        and safe_url(job["url"])
        and host(job["url"]) != host(url)
        and job["kind"] in {"shop", "agency"}
    ):
        facts.append(fact("listing", f"{job['url']} → {url}", job["url"]))
        official = url
        company = page["name"] or company
    if job["kind"] == "profile":
        official = next((u for u, t, _ in page["links"] if t.lower() == "visit website" and safe_url(u)), "")
        company = next((v for tag, v, _ in page["headings"] if tag == "h1"), company)
    for k, p in [
        ("product", pattern),
        ("channel", RETAIL if mode == "retailer" else BUYERS),
        ("role", AGENT),
        ("sector", SECTOR),
        ("territory", GEO.get(country, re.compile("(?!)"))),
        ("pack", PACK),
    ]:
        if k == "sector" and not (
            keywords.product_names(words) or SECTOR.fullmatch(words) or words == "gift wrap"
        ):
            continue
        candidates = lines
        if k == "territory":
            candidates = [
                line
                for line in lines
                if not re.search(
                    r"choose (?:a )?country|country.selector|(?:GBP|USD|CAD)\s*[$£]|\b(?:EUR|GBP|USD)\b.{0,80}\b(?:EUR|GBP|USD)\b",
                    line,
                    re.I,
                )
            ]
            candidates.sort(
                key=lambda line: not bool(
                    re.search(
                        r"store|visit|ship|location|territor|serving|located|delivery|based|retailer",
                        line,
                        re.I,
                    )
                )
            )
        if k in {"product", "pack"}:
            candidates = [
                label
                for _, label, _ in page["links"]
                if pattern.search(label) and PACK.search(label) and len(label) > 8
            ] + lines
        if k in {"channel", "role"}:
            candidates = positive_clauses(candidates)
        elif k in {"product", "pack", "sector", "territory"}:
            candidates = scope_clauses(candidates)
        quote = first(candidates, p)
        if quote:
            facts.append(fact(k, quote, url))
    if BAD_PATH.search(urlsplit(url).path) or JOBS.search(page["title"]):
        return company, official, [fact("exclude", "招聘或编辑页面 · " + page["title"], url)]
    trade = first(lines, TRADE_ONLY)
    if mode == "retailer" and not trade and not first(lines, INDIVIDUAL):
        trade = first(
            [
                line
                for line in lines
                if not re.search(
                    r"\b(?:no|without|zero) (?:required )?(?:minimum order|MOQ)|minimum order (?:is )?not required",
                    line,
                    re.I,
                )
            ],
            B2B,
        )
    affirmative = list(positive_clauses(lines))
    manufacturer = first(
        affirmative,
        re.compile(
            r"\b(?:(?:we are|is|as) (?:an? |the )?(?:(?:professional|leading|specialist|ribbon|bow|and) ){0,5}manufacturer"
            r"|our (?:own )?(?:factory|production lines?)|we (?:own|operate) (?:a |our )?factory"
            r"|OEM(?:/ODM)? (?:manufacturer|factory|production|services?)|manufacturer and exporter)\b",
            re.I,
        ),
    )
    direct_agency = first(
        affirmative,
        re.compile(
            r"brands we represent|we represent (?:brands|manufacturers)|we (?:are|act as) (?:an? )?(?:sales|buying|sourcing) (?:rep|agen)",
            re.I,
        ),
    )
    if direct_agency:
        facts.append(fact("agency_identity", direct_agency, url))
    wholesale = wholesale_position(lines)
    if wholesale:
        facts.append(fact("wholesale", wholesale, url))
        consumer = first(affirmative, INDIVIDUAL)
        if consumer:
            facts.append(fact("individual", consumer, url))
    if manufacturer:
        facts.append(fact("manufacturer", manufacturer, url))
    physical = first(
        affirmative,
        re.compile(
            r"open to the public|visit our (?:shop|store)|available (?:to buy )?in our shop|retail shop|shop opening hours",
            re.I,
        ),
    )
    if mode == "retailer" and physical:
        facts.append(fact("channel", physical, url))
        facts.append(fact("individual", physical, url))
    if mode == "retailer" and trade:
        facts.append(fact("exclude", trade, url))
    if mode == "retailer" and re.search(r"archery|compound bow|violin bow", page["title"], re.I):
        facts.append(fact("exclude", page["title"], url))
    if official and host(url) == host(official):
        restricted = page.get("contact_scope")
        declared = {v.casefold() for k, v in page.get("org_fields", []) if k == "email"}
        for address in page["emails"] + EMAIL.findall(" ".join(lines)):
            if restricted and address.casefold() not in declared:
                continue
            if (
                EMAIL.fullmatch(address)
                or (address in page["emails"] and re.fullmatch(r"[a-z0-9._+-]+@[a-z0-9.-]+", address, re.I))
            ) and address.split("@")[-1].lower() == host(url):
                facts.append(fact("contact", address, url))
                break
        phone = next(
            ((u, t) for u, t, _ in page["links"] if re.fullmatch(r"tel:\+?[0-9(). -]{6,24}", u, re.I)), None
        )
        if phone and not restricted:
            facts.append(fact("phone", phone[0][4:], url))
        profiles = [v for k,v in page.get("org_fields",[]) if k=="social"]
        if not restricted:
            profiles.extend(page.get("footer_links",[]))
        unique = {}
        for value in profiles:
            if profile := social_profile(value):
                unique.setdefault(profile.casefold(),profile)
            if len(unique)>=8:
                break
        for profile in unique.values():
            facts.append(fact("social",profile,url))
        known = {(f["kind"], f["quote"].casefold()) for f in facts}
        for key, value in page.get("org_fields",[]):
            if key in ("product_line","company_intro"):
                facts.append(fact(key,value,url))
                continue
            kind = public_field(key,value,url)
            if not kind:
                continue
            identity = (kind,value.casefold())
            if identity not in known:
                facts.append(fact(kind,value,url))
                known.add(identity)
        for u, t, _ in page["links"]:
            if not restricted and contact_label(t) and business_link(url,u):
                facts.append(fact("contact_page", t, u))
                break
    return company, official, facts


def assess(mode, evidence, words=""):
    by_kind = {f["kind"]: f for f in evidence}
    if "manufacturer" in by_kind and not (
        ("individual" in by_kind) if mode == "retailer" else ("agency_identity" in by_kind)
    ):
        return "排除", "公司自述生产或经营工厂，缺少独立的目标渠道证据"
    if "exclude" in by_kind:
        return "排除", "来源明确属于上游、招聘或无关品类"
    if mode == "retailer" and "wholesale" in by_kind and "individual" not in by_kind:
        return "待核实", "网页明确面向批发，缺少独立的个人零售证据"
    if (
        mode == "retailer"
        and re.search(r"small packs?|gift bows?|finished bows?", words, re.I)
        and "pack" not in by_kind
    ):
        return "待核实", "找到相关品类，但尚缺小包装或成品礼品蝴蝶结证据"
    required = {"retailer": {"product", "channel"}, "intermediary": {"role", "channel"}}[mode]
    if mode == "intermediary" and not ({"product", "sector"} & by_kind.keys()):
        return "待核实", "缺少相关产品或代理品类证据"
    missing = required - by_kind.keys()
    if missing:
        labels = {
            "product": "目标产品",
            "channel": "消费者购买渠道" if mode == "retailer" else "下游零售买家",
            "role": "代理职能",
        }
        return "待核实", "缺少" + "、".join(labels[k] for k in sorted(missing)) + "证据"
    if "territory" not in by_kind:
        return "待核实", "已找到产品及渠道依据，市场覆盖待核实"
    return (
        "匹配",
        "可零售的产品和消费者渠道均有依据" if mode == "retailer" else "相关代理品类、下游买家和地区均有依据",
    )


def followups(page, job, company, website, mode, words, terms, evidence, depth, routes_qualified):
    if depth >= 3:
        return [], []
    out = []
    new_terms = []
    url = page["url"]
    if job["kind"] == "profile" and website:
        out.append(
            task(
                website,
                "agency",
                91,
                "名录档案给出了官网，优先核实其品类与买家渠道",
                name=company,
                website=website,
            )
        )
        return out, new_terms
    pattern = exact_pattern(words)
    context = dict(name=company, website=website or url)
    signal = any(f["kind"] in {"channel", "product", "sector"} for f in evidence)
    for u, label, _ in page["links"]:
        if not business_link(url,u):
            continue
        if contact_label(label):
            if page.get("contact_scope"):
                continue
            out.append(task(u, "contact", 84, "从该公司自己公布的联系页补充业务联系方式", **context))
        elif pattern.search(label) and len(label) > 3:
            out.append(
                task(
                    u,
                    "product",
                    86 if signal else 66,
                    "在已发现的网站继续核实商品 · " + label[:80],
                    **context,
                )
            )
            # Derive a concrete phrase from the public anchor, not a preset query list.
            match = re.search(
                r"\b([a-z][a-z-]{2,18}(?:\s+[a-z][a-z-]{2,18})?\s+(?:ribbons?|bows?))\b", label, re.I
            )
            if match and routes_qualified and len(terms) + len(new_terms) < 5:
                phrase = match[1].lower()
                if (
                    phrase not in terms + new_terms
                    and phrase not in words
                    and not re.search(r"\b(?:all|shop|our|view|more|the|and|with)\b", phrase)
                ):
                    new_terms.append(phrase)
                    if page["form"]:
                        action, param = page["form"]
                        p = urlsplit(action)
                        query = dict(parse_qsl(p.query))
                        query[param] = phrase
                        target = urlunsplit((p.scheme, p.netloc, p.path, urlencode(query), ""))
                        out.append(
                            task(target, "refine", 93, "官网商品名称产生了新检索词 · " + phrase, **context)
                        )
                    else:
                        out.append(
                            task(u, "refine", 93, "沿实际商品链接核实新细分品类 · " + phrase, **context)
                        )
        elif mode == "intermediary" and re.search(
            r"our (?:brands|retailers|territories)|who we are|about us|lines we represent", label, re.I
        ):
            out.append(task(u, "agency", 88, "代理官网列出了品牌、客户或地区页面 · " + label[:80], **context))
        elif re.fullmatch(r"next(?: page)?|下一页|›", label, re.I):
            out.append(task(u, job["kind"], 71, "沿来源公布的下一页继续寻找业务线索", **context))
    return out, new_terms
