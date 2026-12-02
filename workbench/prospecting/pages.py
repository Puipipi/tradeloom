"""Read business HTML, without scripts, cookies, credentials, or third-party search services."""

from html import unescape
from html.parser import HTMLParser
from ipaddress import ip_address
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
import http.client
import hashlib
import posixpath
import re
import socket


class SourceError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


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
        self.footer = 0
        self.footer_links = []

    def flush(self):
        line = text(" ".join(self.buffer))[:500]
        if line and (not self.lines or self.lines[-1] != line):
            self.lines.append(line)
        self.buffer = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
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
        return dict(
            url=self.url,
            title=text(self.title)[:220],
            name=self.name,
            lines=self.lines[:3000],
            links=self.links[:1800],
            headings=self.headings[:500],
            form=self.search_form,
            emails=self.emails[:30],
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


def fetch(url, allowed_hosts=()):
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
                    url = urljoin(url, r.headers["Location"])
                    continue
                if r.headers.get("cf-mitigated", "").strip().lower() == "challenge":
                    raise ChallengeError(r.status, "Cloudflare")
                if r.status not in {200, 403, 503}:
                    raise SourceError(f"来源返回 HTTP {r.status}", status=r.status)
                if r.status != 200 and r.headers.get_content_type() not in {
                    "text/html",
                    "application/xhtml+xml",
                }:
                    raise SourceError(f"来源返回 HTTP {r.status}", status=r.status)
                if r.headers.get_content_type() not in {"text/html", "application/xhtml+xml"}:
                    raise SourceError("来源不是 HTML")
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
                    raise SourceError(f"来源返回 HTTP {r.status}", status=r.status)
                return page
        except (OSError, http.client.HTTPException, ValueError, LookupError) as exc:
            raise SourceError("来源无法读取") from exc
        finally:
            transport.close()
    raise SourceError("来源重定向次数超限")
