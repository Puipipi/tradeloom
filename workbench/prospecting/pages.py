"""Read business HTML, without scripts, cookies, credentials, or third-party search services."""

from html import unescape
from html.parser import HTMLParser
from itertools import islice
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import ceil
from ipaddress import ip_address
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
import http.client
import json
import hashlib
import posixpath
import re
import socket
import ssl


class SourceError(Exception):
    def __init__(self, message, status=None, delay=0):
        super().__init__(message)
        self.status = status
        self.delay = delay


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def safe_url(value):
    if not isinstance(value, str) or len(value) > 1600 or re.search(r"[\s\\\x00-\x1f]", value):
        return ""
    try:
        p = urlsplit(value)
        host = p.hostname or ""
        if (
            p.scheme not in {"https", "http"}
            or p.username
            or p.password
            or p.port not in (None, 443 if p.scheme == "https" else 80)
            or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z]{2,63}", host)
            or (host.removeprefix("www.") == "020.co.uk" and p.path.lower().startswith("/cgi-bin/"))
            or host.endswith((".local", ".localhost", ".internal", ".invalid", ".test"))
        ):
            return ""
        if re.search(
            r"/(?:api|wp-json|graphql|cdn|assets|admin|login|account|checkout|cart)(?:/|$)|\.(?:json|xml|pdf|zip|jpe?g|png|svg|css|js)$",
            p.path,
            re.I,
        ):
            return ""
        return urlunsplit((p.scheme, host, p.path or "/", p.query, ""))
    except ValueError:
        return ""


def host(url):
    return (urlsplit(url).hostname or "").removeprefix("www.")


def canonical(url):
    url = safe_url(url)
    if not url:
        return ""
    p = urlsplit(url)
    query = sorted(
        (k, v)
        for k, v in parse_qsl(p.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in {"gclid", "fbclid", "msclkid"}
    )
    path = re.sub(
        r"%([0-9A-Fa-f]{2})",
        lambda m: chr(int(m[1], 16))
        if re.fullmatch(r"[\w.~-]", chr(int(m[1], 16)), re.ASCII)
        else m[0].upper(),
        p.path,
    )
    return urlunsplit(("https", host(url), posixpath.normpath(path).rstrip("/") or "/", urlencode(query), ""))


def text(value):
    return " ".join(unescape(value).split())


EMAIL = re.compile(
    r"(?<![\w.+-])(?:sales|hello|trade|contact|info|enquiries|inquiries|customerservice|wholesale)@[a-z0-9.-]+\.[a-z]{2,}",
    re.I,
)


def public_field(key, value, url):
    if key=="email" and EMAIL.fullmatch(value) and value.rsplit("@",1)[1].lower()==host(url):
        return "contact"
    if key=="telephone" and re.fullmatch(r"\+?[0-9(). -]{6,24}",value) and len(re.sub(r"\D","",value))>=6:
        return "phone"
    return ""


def many(value):
    return value[:30] if isinstance(value,list) else [value]


SOCIAL_PATHS = {
    "linkedin.com": "/company/",
    "instagram.com": "/",
    "facebook.com": "/",
    "youtube.com": "/@",
    "tiktok.com": "/@",
    "pinterest.com": "/",
}


def social_profile(value):
    """A profile address is a lead only. Don't follow, re-fetch or copy tracking parameters."""
    url = safe_url(value)
    if not url:
        return ""
    domain = host(url)
    prefix = SOCIAL_PATHS.get(domain)
    path = urlsplit(url).path.removesuffix("/")
    if not prefix or not path.startswith(prefix):
        return ""
    slug = path[len(prefix):]
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{1,79}",slug) or slug.lower() in {
        "share","sharer","sharer.php","share.php","dialog","plugins","profile.php","posts",
        "help","login","signup","search","reel","reels","stories","watch","explore","accounts",
        "pin","p","user","groups","events","pages","settings","about","photo.php","intent",
    }:
        return ""
    return "https://" + domain + path


def plain_field(value, limit=90):
    if not isinstance(value,str) or len(value)>2000:
        return ""
    value = text(value)
    if re.search(r"[<>@\x00-\x1f]|(?:https?|javascript):",value,re.I):
        return ""
    return value if len(value)<=limit else value[:limit-1]+"…"


def product_line(item, url):
    """Summarize explicitly published product families, without following links or offers."""
    if item.get("url") and host(safe_url(item["url"])) != host(url):
        return ""
    name = plain_field(item.get("name"))
    if not name:
        return ""
    variants = []
    for child in many(item.get("hasVariant")):
        if not isinstance(child,dict) or "Product" not in many(child.get("@type")):
            continue
        if child.get("url") and host(safe_url(child["url"]))!=host(url):
            continue
        example = " / ".join(filter(None,(plain_field(child.get(k),22) for k in ("color","size","material"))))
        example = example or plain_field(child.get("name"),54)
        if example and example not in variants:
            variants.append(example)
        if len(variants)>=3:
            break
    category = plain_field(item.get("category"),50)
    return name + (" · "+category if category else "") + (" · 规格示例 "+"、".join(variants) if variants else "")


_ORGANIZATIONS = ("Organization", "Corporation", "LocalBusiness", "Store", "OnlineStore")


def _declarations(payload):
    try:
        items = json.loads(payload)
    except (ValueError, RecursionError):
        yield None  # A broken block cannot prove absence.
        return
    for item in items if isinstance(items, list) else [items]:
        if isinstance(item, dict):
            yield item
            graph = item.get("@graph", [])
            for node in graph if isinstance(graph, list) else [graph]:
                yield node if isinstance(node, dict) else None
        else:
            yield None


def _profile_organization(nodes, url):
    """A shared host is insufficient when the page describes multiple businesses."""
    def identity(node):
        value = node.get("@id") if isinstance(node, dict) else None
        if isinstance(value, str) and value.startswith("#"):
            value = url.split("#", 1)[0] + value
        # Keep the fragment: #store and #agency are separate identities.
        return value if safe_url(value) and host(value) == host(url) else None

    candidates, targets = [], set()
    for node in nodes:
        types = many(node.get("@type"))
        location = node.get("url") or node.get("@id")
        if any(t in ("WebPage", "ProfilePage", "AboutPage", "ContactPage") for t in types):
            if "mainEntity" in node and canonical(location) == canonical(url):
                targets.add(identity(node["mainEntity"]))
        if any(t in _ORGANIZATIONS for t in types):
            if safe_url(location) and host(location) == host(url):
                candidates.append(node)
    if targets:
        if None in targets or len(targets) != 1:
            return None
        candidates = [node for node in candidates if identity(node) in targets]
    return candidates[0] if len(candidates) == 1 else None


def business_metadata(payload, url, *, complete=True, scope=None):
    """Read the page's declarations together, without fetching contexts or executing scripts."""
    blocks = [payload] if isinstance(payload, str) else payload
    parsed = list(islice((node for block in blocks for node in _declarations(block)), 51))
    nodes = [node for node in parsed if node is not None]
    # Do not resolve identity from a truncated graph.
    complete = complete and len(parsed) <= 50
    primary = _profile_organization(nodes, url) if complete else None
    if scope is not None:
        organizations = sum(any(t in _ORGANIZATIONS for t in many(node.get("@type"))) for node in nodes)
        # A resolved mainEntity can authorize its own declarations, never neighboring links.
        if not complete or None in parsed:
            scope["contact_scope"] = "incomplete"
        elif organizations and primary is None:
            scope["contact_scope"] = "ambiguous"
        elif organizations > 1:
            scope["contact_scope"] = "primary_only"
    for org in nodes[:50]:
        if any(t in ("ProductGroup","Product") for t in many(org.get("@type"))):
            if summary := product_line(org,url):
                yield "product_line",summary
            continue
        if org is not primary:
            continue
        if description := plain_field(org.get("description"),240):
            yield "company_intro",description
        for value in many(org.get("sameAs")):
            if profile := social_profile(value):
                yield "social", profile
        for entry in [org,*many(org.get("contactPoint"))]:
            if not isinstance(entry,dict):
                continue
            if entry is not org and entry.get("@type","ContactPoint") != "ContactPoint":
                continue
            for key in ("email", "telephone"):
                for value in many(entry.get(key)):
                    if isinstance(value,str) and len(value)<=160 and public_field(key,value.strip(),url):
                        yield key, value.strip()


class PageParser(HTMLParser):
    def __init__(self, url):
        super().__init__(convert_charrefs=True)
        self.url = url
        self.hidden = 0
        self.tag = ""
        self.lines = []
        self.links = []
        self.headings = []
        self.buffer = []
        self.anchor = None
        self.form = None
        self.search_form = None
        self.name = ""
        self.title = ""
        self.title_on = False
        self.heading = ""
        self.heading_data = []
        self.emails = []
        self.ld_blocks = []
        self.ld = None
        self.ld_remaining = 262144
        self.footer = 0
        self.footer_links = []

    def flush(self):
        line = text(" ".join(self.buffer))[:500]
        if line and (not self.lines or self.lines[-1] != line):
            self.lines.append(line)
        self.buffer = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if not self.hidden and tag == "script" and self.ld_remaining >= 0 and not a.get("src"):
            if (a.get("type") or "").split(";")[0].strip().lower() == "application/ld+json":
                self.ld = []
        if tag in {"footer", "header", "nav"}:
            self.footer += 1
        if tag in {"script", "style", "noscript", "svg", "template"}:
            self.hidden += 1
        if self.hidden:
            return
        if tag in {"p", "div", "h1", "h2", "h3", "h4", "h5", "li", "br", "section", "article", "button"}:
            self.flush()
        if tag in ("h1", "h2", "h3", "h4", "h5"):
            self.heading = tag
            self.heading_data = []
        if tag == "title":
            self.title_on = True
        if tag == "meta" and a.get("property") == "og:site_name":
            self.name = text(a.get("content") or "")[:200]
        if tag == "a":
            href = a.get("href") or ""
            if self.footer:
                self.footer_links.append(urljoin(self.url, href))
            if href.startswith("mailto:"):
                self.emails.append(href[7:].split("?")[0])
            self.anchor = (
                urljoin(self.url, href),
                [a.get("aria-label") or a.get("title") or ""],
                len(self.lines),
            )
        if tag == "form":
            self.form = (urljoin(self.url, a.get("action") or self.url), (a.get("method") or "get").lower())
        if (
            self.form
            and tag == "input"
            and a.get("name") in {"s", "q", "query", "search"}
            and (a.get("type") or "text").lower() in {"text", "search"}
            and self.form[1] == "get"
            and host(self.form[0]) == host(self.url)
        ):
            self.search_form = [self.form[0], a["name"]]

    def handle_data(self, data):
        if self.ld is not None:
            self.ld_remaining -= len(data)
            if self.ld_remaining >= 0:
                self.ld.append(data)
            else:
                self.ld = None
            return
        if self.hidden:
            return
        self.buffer.append(data)
        if self.anchor:
            self.anchor[1].append(data)
        if self.title_on:
            self.title += data
        if self.heading:
            self.heading_data.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.ld is not None:
            if self.ld:
                self.ld_blocks.append("".join(self.ld))
            self.ld = None
        if tag in {"footer", "header", "nav"}:
            self.footer = max(0, self.footer - 1)
        if tag in {"script", "style", "noscript", "svg", "template"}:
            self.hidden = max(0, self.hidden - 1)
            return
        if self.hidden:
            return
        if tag == "a" and self.anchor:
            link, label, index = self.anchor
            self.links.append([link, text(" ".join(label))[:230], index])
            self.anchor = None
        if tag == self.heading:
            self.headings.append([tag, text(" ".join(self.heading_data))[:250], len(self.lines)])
            self.heading = ""
        if tag == "title":
            self.title_on = False
        if tag == "form":
            self.form = None
        if tag in {"p", "div", "h1", "h2", "h3", "h4", "h5", "li", "button"}:
            self.flush()

    def document(self):
        self.flush()
        org_fields = []
        scope = {}
        complete = self.ld_remaining >= 0 and self.ld is None
        for field in business_metadata(self.ld_blocks, self.url, complete=complete, scope=scope):
            if field[0] == "product_line" and sum(old[0] == "product_line" for old in org_fields) >= 5:
                continue
            if field not in org_fields:
                org_fields.append(field)
            if len(org_fields) >= 30:
                break
        return dict(
            url=self.url,
            title=text(self.title)[:220],
            name=self.name,
            lines=self.lines[:3000],
            links=self.links[:1800],
            headings=self.headings[:500],
            form=self.search_form,
            emails=self.emails[:30],
            org_fields=org_fields,
            **scope,
            footer_links=self.footer_links[:250],
        )


class ChallengeError(SourceError):
    def __init__(self, status=None, provider=""):
        self.provider = provider
        detail = f"（HTTP {status}）" if status else ""
        super().__init__(
            (provider + " " if provider else "") + "网站要求浏览器验证，自动读取已停止" + detail, status
        )


def challenge_document(page):
    title = page.get("title", "").strip().lower().rstrip(".… ")
    lines = " ".join(page.get("lines", [])[:20]).lower()
    return title in {
        "just a moment",
        "checking your browser",
        "verify you are human",
        "attention required! | cloudflare",
    } and any(
        x in lines
        for x in (
            "verify you are human",
            "verification",
            "checking your browser",
            "enable javascript and cookies",
            "security of your connection",
            "cloudflare ray id",
        )
    )


def retry_seconds(value, now=None):
    value = (value or "").strip()
    if re.fullmatch("[0-9]{1,9}",value):
        return int(value)
    if not value or len(value)>80:
        return 0
    try:
        when = parsedate_to_datetime(value)
        if not when.tzinfo:
            when = when.replace(tzinfo=timezone.utc)
        return max(0,ceil((when-(now or datetime.now(timezone.utc))).total_seconds()))
    except (ValueError, TypeError, OverflowError):
        return 0


def status_error(status, retry_after=None):
    guidance = {
        401:"网站需要登录，请改用公开的公司介绍或产品页",
        403:"网站拒绝访问，请使用其他公开资料",
        404:"网页不存在，请核对网址或从企业首页重新查找",
        410:"该网页已移除，请核对最新官网",
        429:"网站限制了访问频率，请稍后再试",
        503:"网站暂时无法提供服务，请稍后再试",
    }
    note = guidance.get(status, "网站服务异常，请稍后再试" if status>=500 else "请核对公开页面网址")
    delay = retry_seconds(retry_after) if status in (429,503) else 0
    return SourceError(f"来源返回 HTTP {status} · {note}",status,delay=delay)


def fetch(url, allowed_hosts=(), *, follow_redirects=True):
    for _ in range(3):
        url = safe_url(url)
        if not url:
            raise SourceError("不是可读取的公开网页")
        if allowed_hosts and host(url) not in allowed_hosts:
            raise SourceError("公司资料页重定向到其他域名")
        parts = urlsplit(url)
        port = 443 if parts.scheme == "https" else 80
        transport = (http.client.HTTPSConnection if port == 443 else http.client.HTTPConnection)(
            parts.hostname, port, timeout=6
        )
        try:
            addresses = socket.getaddrinfo(parts.hostname, port, type=socket.SOCK_STREAM)
            if not addresses or not all(ip_address(a[4][0]).is_global for a in addresses):
                raise SourceError("目标不是公网地址")

            # Dial a validated numeric address; HTTPS still authenticates the original hostname.
            def connect_public(_address, timeout, source_address=None):
                last = None
                for family, kind, proto, _, address in addresses[:3]:
                    sock = socket.socket(family, kind, proto)
                    try:
                        sock.settimeout(timeout)
                        sock.connect(address)
                        return sock
                    except OSError as exc:
                        sock.close()
                        last = exc
                raise last

            transport._create_connection = connect_public
            target = parts.path + (("?" + parts.query) if parts.query else "")
            transport.request(
                "GET",
                target,
                headers={
                    "Accept": "text/html,application/xhtml+xml",
                    "User-Agent": "TradeLoom/1.0 (public business research)",
                },
            )
            with transport.getresponse() as r:
                if r.status in {301, 302, 303, 307, 308} and r.headers.get("Location"):
                    if not follow_redirects:
                        raise SourceError("原页面发生重定向，单页核对已停止")
                    url = urljoin(url, r.headers["Location"])
                    continue
                if r.headers.get("cf-mitigated", "").strip().lower() == "challenge":
                    raise ChallengeError(r.status, "Cloudflare")
                if r.status not in {200, 403, 503}:
                    raise status_error(r.status,r.headers.get("Retry-After"))
                if r.status != 200 and r.headers.get_content_type() not in {
                    "text/html",
                    "application/xhtml+xml",
                }:
                    raise status_error(r.status,r.headers.get("Retry-After"))
                if r.headers.get_content_type() not in {"text/html", "application/xhtml+xml"}:
                    raise SourceError("来源不是 HTML 网页，请提供公司介绍或产品页网址")
                body = r.read(2_000_001)
                if len(body) > 2_000_000:
                    raise SourceError("页面超出读取上限")
                parser = PageParser(url)
                parser.feed(body.decode(r.headers.get_content_charset() or "utf8", errors="replace"))
                page = parser.document()
                if challenge_document(page) or (
                    page["title"].strip().lower().rstrip(".… ") == "just a moment"
                    and b"/cdn-cgi/challenge-platform/" in body.lower()
                ):
                    raise ChallengeError(
                        r.status, "Cloudflare" if "cloudflare" in r.headers.get("Server", "").lower() else ""
                    )
                if r.status != 200:
                    raise status_error(r.status,r.headers.get("Retry-After"))
                return page
        except ssl.SSLCertVerificationError as exc:
            raise SourceError("无法核实网站证书，已停止读取。请核对网址和系统时间") from exc
        except socket.gaierror as exc:
            raise SourceError("无法解析网站域名，请核对网址和网络连接") from exc
        except TimeoutError as exc:
            raise SourceError("等待网站响应超时，请稍后重试或补充公开资料") from exc
        except ConnectionError as exc:
            raise SourceError("网站连接未成功或已中断，请检查网络后重试") from exc
        except (OSError, http.client.HTTPException, ValueError, LookupError) as exc:
            raise SourceError("来源无法读取，请核对网址或补充公开资料") from exc
        finally:
            transport.close()
    raise SourceError("来源重定向次数超限")
