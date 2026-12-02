"""中心助手连接器：邮箱（POP3/SMTP）、Cloudflare API、站点地图。

传输层可注入：HTTP 走 HTTPTransport（urllib），POP3 经 pop3_factory 替换，
SMTP 经 smtp_factory 替换；测试用假传输构造，不触网。只使用标准库。
"""

from __future__ import annotations

import json
import poplib
import socket
import smtplib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from typing import Callable

HTTPTransport = Callable[[str, str, dict[str, str], float], tuple[int, dict[str, str], bytes]]

_CLOUDFLARE_BASE = "https://api.cloudflare.com/client/v4"
_SITEMAP_NAMESPACE = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
_HTTP_TIMEOUT_SECONDS = 15.0


class ConnectorError(RuntimeError):
    """连接器可预期的失败；code 供 API 与页面展示。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _urlopen_transport(method: str, url: str, headers: dict[str, str], timeout: float):
    request = urllib.request.Request(url, data=None, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers.items()), response.read()
    except urllib.error.HTTPError as error:
        try:
            return error.code, dict(error.headers.items()) if error.headers else {}, error.read()
        finally:
            error.close()


def _default_pop3_factory(host: str, port: int, use_ssl: bool):
    if use_ssl:
        return poplib.POP3_SSL(host, port, timeout=15)
    return poplib.POP3(host, port, timeout=15)


def _default_smtp_factory(host: str, port: int, use_ssl: bool):
    if use_ssl:
        return smtplib.SMTP_SSL(host, port, timeout=15)
    return smtplib.SMTP(host, port, timeout=15)


# ---------------------------------------------------------------------------
# 邮箱（POP3 收信；SMTP 发信仅在人工确认后由 service 调用）
# ---------------------------------------------------------------------------

def pop3_login(config: dict, credentials: dict, *, pop3_factory=None):
    """建立 POP3 会话并登录，返回 (client, message_count)。调用方负责 quit()。"""
    factory = pop3_factory or _default_pop3_factory
    host = config["host"]
    port = int(config["port"])
    use_ssl = bool(config.get("use_ssl", True))
    try:
        client = factory(host, port, use_ssl)
    except (OSError, socket.timeout, poplib.error_proto) as error:
        raise ConnectorError("email_connect_failed", f"无法连接邮箱服务器 {host}:{port}") from error
    try:
        client.user(config["username"])
        client.pass_(credentials["password"])
        count, _octets = client.stat()
        return client, count
    except poplib.error_proto as error:
        try:
            client.quit()
        except Exception:
            pass
        raise ConnectorError("email_auth_failed", "邮箱服务器拒绝了登录信息") from error
    except (OSError, socket.timeout) as error:
        try:
            client.quit()
        except Exception:
            pass
        raise ConnectorError("email_connect_failed", "邮箱连接中断") from error


def pop3_list_messages(client, *, limit: int = 50) -> list[dict]:
    """列出邮箱内邮件（UIDL + 头部摘要），按服务器顺序返回。"""
    _response, uidl_lines, _octets = client.uidl()
    raw = b"\n".join(uidl_lines) if isinstance(uidl_lines, (list, tuple)) else uidl_lines
    tokens = raw.decode("ascii", errors="replace").split()
    # uidl 响应行为 "<序号> <唯一标识>" 对；解析回 (message_number, uidl) 列表。
    pairs: list[tuple[int, str]] = []
    for index in range(0, len(tokens) - 1, 2):
        try:
            pairs.append((int(tokens[index]), tokens[index + 1]))
        except ValueError:
            raise ConnectorError("email_invalid_response", "邮箱 UIDL 响应格式无效") from None
    parser = BytesParser(policy=policy.default)
    messages: list[dict] = []
    for number, uidl in pairs[-limit:]:
        # TOP n 30：头部 + 前 30 行正文，够做预览；完整取正文交给派发后的执行方。
        response_lines, _octets = client.top(number, 30)
        header_blob = b"\r\n".join(response_lines)
        parsed = parser.parsebytes(header_blob)
        body_text = ""
        try:
            if parsed.is_multipart():
                for part in parsed.walk():
                    if part.get_content_type() == "text/plain" and not part.get_content_disposition():
                        payload = part.get_payload(decode=True)
                        if payload:
                            charset = part.get_content_charset() or "utf-8"
                            body_text = payload.decode(charset, errors="replace")
                            break
            elif not parsed.is_multipart():
                payload = parsed.get_payload(decode=True)
                if payload:
                    body_text = payload.decode(parsed.get_content_charset() or "utf-8", errors="replace")
        except Exception:
            body_text = ""
        messages.append({
            "uidl": uidl,
            "from": str(parsed.get("From", ""))[:500],
            "subject": str(parsed.get("Subject", ""))[:500],
            "date": str(parsed.get("Date", ""))[:100],
            "body_preview": body_text.strip()[:500],
        })
    return messages


def smtp_send(config: dict, credentials: dict, *, to_address: str, subject: str, body: str, smtp_factory=None) -> None:
    """SMTP 发信。仅供人工确认后的 service.send_email 调用，助手自身不得触发。"""
    factory = smtp_factory or _default_smtp_factory
    use_ssl = bool(config.get("use_ssl", True))
    message = EmailMessage()
    message["From"] = config["username"]
    message["To"] = to_address
    message["Subject"] = subject
    message.set_content(body)
    try:
        client = factory(config["smtp_host"], int(config["smtp_port"]), use_ssl)
    except smtplib.SMTPAuthenticationError as error:
        raise ConnectorError("email_auth_failed", "SMTP 服务器拒绝了登录信息") from error
    except (OSError, socket.timeout) as error:
        raise ConnectorError("email_connect_failed", f"无法连接 SMTP 服务器 {config['smtp_host']}:{config['smtp_port']}") from error
    try:
        try:
            client.starttls(context=None) if not use_ssl else None
        except smtplib.SMTPException:
            pass
        client.login(config["username"], credentials["password"])
        client.send_message(message)
        client.quit()
    except smtplib.SMTPAuthenticationError as error:
        raise ConnectorError("email_auth_failed", "SMTP 服务器拒绝了登录信息") from error
    except (smtplib.SMTPException, OSError, socket.timeout) as error:
        raise ConnectorError("email_send_failed", "邮件发送失败") from error


# ---------------------------------------------------------------------------
# Cloudflare（只读：zones / dns_records）
# ---------------------------------------------------------------------------

def _cloudflare_request(transport: HTTPTransport, api_token: str, path: str) -> list:
    url = f"{_CLOUDFLARE_BASE}{path}"
    status, _headers, body = transport(
        "GET", url,
        {"Authorization": f"Bearer {api_token}", "Accept": "application/json"},
        _HTTP_TIMEOUT_SECONDS,
    )
    if status in (401, 403):
        raise ConnectorError("cloudflare_auth_failed", "Cloudflare 拒绝了 API Token")
    if status != 200:
        raise ConnectorError("cloudflare_http_error", f"Cloudflare 返回了 HTTP {status}")
    try:
        payload = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ConnectorError("cloudflare_invalid_response", "Cloudflare 响应格式无效") from None
    if not isinstance(payload, dict) or payload.get("success") is not True \
            or not isinstance(payload.get("result"), list):
        errors = payload.get("errors") if isinstance(payload, dict) else None
        detail = str(errors[0]) if isinstance(errors, list) and errors else "Cloudflare 响应格式无效"
        raise ConnectorError("cloudflare_invalid_response", detail[:200])
    return payload["result"]


def list_zones(transport: HTTPTransport, api_token: str) -> list[dict]:
    rows = _cloudflare_request(transport, api_token, "/zones?per_page=50")
    zones = []
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("id"), str) and isinstance(row.get("name"), str):
            zones.append({"id": row["id"], "name": row["name"]})
    return zones


def list_dns_records(transport: HTTPTransport, api_token: str, zone_id: str) -> list[dict]:
    encoded = urllib.parse.quote(zone_id, safe="")
    rows = _cloudflare_request(transport, api_token, f"/zones/{encoded}/dns_records?per_page=100")
    records = []
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("name"), str) \
                and isinstance(row.get("type"), str) and isinstance(row.get("content"), str):
            records.append({"name": row["name"], "type": row["type"], "content": row["content"]})
    return records


def dns_set_fingerprint(records: list[dict]) -> str:
    import hashlib
    normalized = sorted(
        (record["name"], record["type"], record["content"]) for record in records
    )
    encoded = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 站点地图（只读：robots.txt 引导 + sitemap.xml 解析）
# ---------------------------------------------------------------------------

def _site_origin(site_url: str) -> str:
    parsed = urllib.parse.urlsplit(site_url)
    return f"{parsed.scheme}://{parsed.netloc}"


def _fetch_bytes(transport: HTTPTransport, url: str) -> bytes:
    status, _headers, body = transport("GET", url, {"Accept": "*/*"}, _HTTP_TIMEOUT_SECONDS)
    if status != 200:
        raise ConnectorError("sitemap_http_error", f"{url} 返回了 HTTP {status}")
    return body


def _parse_sitemap_document(root: ET.Element) -> tuple[list[dict], list[str]]:
    """返回 (url 条目列表, 子 sitemap 位置列表)；兼容 urlset 与 sitemapindex。"""
    tag = root.tag.split("}")[-1]
    entries: list[dict] = []
    children: list[str] = []
    if tag == "sitemapindex":
        for node in root.findall(f"{_SITEMAP_NAMESPACE}sitemap"):
            loc = node.findtext(f"{_SITEMAP_NAMESPACE}loc")
            if isinstance(loc, str) and loc.strip():
                children.append(loc.strip())
        return entries, children
    for node in root.findall(f"{_SITEMAP_NAMESPACE}url"):
        loc = node.findtext(f"{_SITEMAP_NAMESPACE}loc")
        if not isinstance(loc, str) or not loc.strip():
            continue
        lastmod = node.findtext(f"{_SITEMAP_NAMESPACE}lastmod")
        entries.append({"loc": loc.strip(), "lastmod": (lastmod or "").strip()})
    return entries, children


def fetch_sitemap_entries(transport: HTTPTransport, site_url: str) -> dict:
    """抓取站点地图：robots.txt 的 Sitemap: 行优先，否则猜 /sitemap.xml。

    返回 {"source": url, "entries": {loc: lastmod}}；sitemapindex 追一层子表。
    """
    origin = _site_origin(site_url)
    source_url = None
    entries: list[dict] = []
    try:
        robots_body = _fetch_bytes(transport, f"{origin}/robots.txt").decode("utf-8", errors="replace")
    except ConnectorError:
        robots_body = ""
    for line in robots_body.splitlines():
        candidate = line.strip()
        if candidate.lower().startswith("sitemap:"):
            source_url = candidate.split(":", 1)[1].strip()
            break
    if not source_url:
        source_url = f"{origin}/sitemap.xml"
    root = _parse_sitemap_bytes(transport, source_url)
    entries, children = _parse_sitemap_document(root)
    for child_url in children[:10]:
        try:
            child_root = _parse_sitemap_bytes(transport, child_url)
        except ConnectorError:
            continue
        child_entries, _grandchildren = _parse_sitemap_document(child_root)
        entries.extend(child_entries)
    merged: dict[str, str] = {}
    for item in entries:
        merged[item["loc"]] = item.get("lastmod", "")
    return {"source": source_url, "entries": merged}


def _parse_sitemap_bytes(transport: HTTPTransport, url: str) -> ET.Element:
    body = _fetch_bytes(transport, url)
    try:
        return ET.fromstring(body)
    except ET.ParseError as error:
        raise ConnectorError("sitemap_invalid", f"站点地图 XML 解析失败：{url}") from error


def sitemap_fingerprint(entries: dict[str, str]) -> str:
    import hashlib
    encoded = json.dumps(sorted(entries.items()), ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 连接测试（dry-run：只连接验证，不取全量、不产生事件、不改 state）
# ---------------------------------------------------------------------------

def test_connection(connection, *, transport: HTTPTransport | None = None, pop3_factory=None) -> dict:
    transport = transport or _urlopen_transport
    config = connection.config if isinstance(connection.config, dict) else {}
    from .crypto import AssistantCryptoError, decrypt_credentials

    if connection.connector_type == "sitemap":
        result = fetch_sitemap_entries(transport, config["site_url"])
        return {"source": result["source"], "urls": len(result["entries"])}
    try:
        credentials = decrypt_credentials(connection.credentials_encrypted)
    except AssistantCryptoError as error:
        raise ConnectorError("credentials_unreadable", str(error)) from error
    if connection.connector_type == "email":
        client, count = pop3_login(config, credentials, pop3_factory=pop3_factory)
        try:
            client.quit()
        except Exception:
            pass
        return {"mailbox_messages": count, "pop3_host": f"{config['host']}:{config['port']}"}
    if connection.connector_type == "cloudflare":
        zones = list_zones(transport, credentials["api_token"])
        return {"zones": len(zones), "zone_names": [zone["name"] for zone in zones[:5]]}
    raise ConnectorError("unknown_connector", f"未知连接器类型：{connection.connector_type}")
