"""On-demand, display-only official tariff references for owner SKU cost review."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
import html
import http.cookiejar
from http.client import HTTPException
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, quote, urlencode
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener


TIMEOUT_SECONDS = 5
MAX_RESPONSE_BYTES = 512 * 1024
CODE_RE = re.compile(r"^[0-9]{4,10}$")
ORIGIN_RE = re.compile(r"^[A-Z]{2}$")
PERCENT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*%\s*$")
OFFICIAL = {
    "US": ("USITC HTS", "https://hts.usitc.gov/search?keyword={code}"),
    "GB": ("UK Trade Tariff", "https://www.trade-tariff.service.gov.uk/commodities/{code}"),
    "EU": ("EU TARIC", "https://ec.europa.eu/taxation_customs/dds2/taric/taric_consultation.jsp?Lang=en"),
}
UNSUPPORTED_OFFICIAL = {
    "JP": ("Japan Customs", "https://www.customs.go.jp/english/tariff/"),
    "AU": ("Australian Border Force", "https://www.abf.gov.au/importing-exporting-and-manufacturing/tariff-classification/current-tariff"),
    "HK": ("Hong Kong Customs", "https://www.customs.gov.hk/en/service-enforcement-information/cargo-clearance/faqs/"),
}
US_API = "https://hts.usitc.gov/reststop/search?keyword={code}"
GB_API = "https://www.trade-tariff.service.gov.uk/api/v2/commodities/{code}"
EU_BASE = "https://ec.europa.eu/taxation_customs/dds2/taric/"


class DutyReferenceError(ValueError):
    """A fixed official provider did not return a safe, usable response."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def normalize_code(value: object) -> str:
    """Accept an exact 4–10 digit tariff code with only ordinary display separators."""
    raw = str(value or "").strip()
    if not raw or len(raw) > 24 or re.search(r"[^0-9. -]", raw):
        raise DutyReferenceError("请输入 4 至 10 位数字税则编码。")
    digits = re.sub(r"[. -]", "", raw)
    if not CODE_RE.fullmatch(digits):
        raise DutyReferenceError("请输入 4 至 10 位数字税则编码。")
    return digits


def _percent(raw: object) -> tuple[Decimal | None, bool]:
    """Return an unambiguous plain ad-valorem rate; explicit Free is zero."""
    text = html.unescape(str(raw or "")).strip()
    if text.lower() in {"free", "exempt", "0", "0.0", "0%"}:
        return Decimal("0"), False
    match = PERCENT_RE.fullmatch(text)
    if not match:
        return None, bool(re.search(r"[¢€£$¥]|/\s*(?:kg|m2|m²|pcs|pair|litre|liter)", text, re.I))
    try:
        value = Decimal(match.group(1))
    except InvalidOperation:
        return None, True
    if not value.is_finite() or value < 0 or value > 1000:
        return None, True
    return value, False


def _get(url: str, *, accept: str, opener=None) -> bytes:
    request = Request(url, headers={"Accept": accept, "User-Agent": "TradeLoom tariff reference/1.0"}, method="GET")
    try:
        response = (opener or build_opener(_NoRedirect)).open(request, timeout=TIMEOUT_SECONDS)
        with response:
            if response.geturl() != url:
                raise DutyReferenceError("官方税则地址发生跳转，已拒绝读取。")
            raw = response.read(MAX_RESPONSE_BYTES + 1)
    except DutyReferenceError:
        raise
    except (HTTPError, URLError, TimeoutError, OSError, HTTPException) as exc:
        raise DutyReferenceError("官方税则暂时不可用，请稍后重试或手动核对。") from exc
    if len(raw) > MAX_RESPONSE_BYTES:
        raise DutyReferenceError("官方税则响应超过大小限制，已拒绝读取。")
    return raw


def _response_code(value: object) -> str | None:
    raw = str(value or "").strip()
    if not raw or len(raw) > 24 or re.search(r"[^0-9. -]", raw):
        return None
    digits = re.sub(r"[. -]", "", raw)
    return digits if CODE_RE.fullmatch(digits) else None


def source_info(market: str, code: object = "") -> tuple[str, str]:
    """Return a fixed official reference link, using a code only after strict validation."""
    market = str(market or "").strip().upper()
    if market in OFFICIAL:
        label, template = OFFICIAL[market]
        try:
            digits = normalize_code(code)
        except DutyReferenceError:
            digits = ""
        if market == "US":
            return label, (template.format(code=quote(digits)) if digits else "https://hts.usitc.gov/")
        if market == "GB":
            return label, (template.format(code=quote(digits)) if digits
                           else "https://www.trade-tariff.service.gov.uk/")
        return label, template
    return UNSUPPORTED_OFFICIAL.get(market, ("官方税则", ""))


def _us(code: str) -> tuple[list[dict], str]:
    url = US_API.format(code=quote(code))
    try:
        payload = json.loads(_get(url, accept="application/json").decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DutyReferenceError("USITC 响应格式无效。") from exc
    if not isinstance(payload, list):
        raise DutyReferenceError("USITC 响应结构无效。")
    exact = [row for row in payload if isinstance(row, dict) and _response_code(row.get("htsno")) == code]
    candidates = []
    for row in exact:
        raw = str(row.get("general") or "").strip()
        rate, specific = _percent(raw)
        candidates.append({"label": "Column 1 General（一般税率）", "raw": raw,
                           "rate": rate, "specific": specific, "kind": "base"})
    if not candidates:
        raise DutyReferenceError("USITC 未返回与输入编码完全一致的项目。")
    return candidates, OFFICIAL["US"][1].format(code=quote(code))


def _gb_index(payload: dict) -> dict:
    result = {}
    for obj in payload.get("included", []):
        if not isinstance(obj, dict) or not obj.get("type") or not obj.get("id"):
            continue
        key = f"{obj['type']}:{obj['id']}"
        if key in result:
            raise DutyReferenceError("英国税则返回了重复的关系标识。")
        result[key] = obj
    return result


def _gb_related(index: dict, obj: dict, name: str) -> dict | None:
    relationships = obj.get("relationships")
    related = relationships.get(name) if isinstance(relationships, dict) else None
    data = related.get("data") if isinstance(related, dict) else None
    return index.get(f"{data.get('type')}:{data.get('id')}") if isinstance(data, dict) else None


def _gb(code: str, today: date) -> tuple[list[dict], str]:
    url = GB_API.format(code=quote(code))
    try:
        payload = json.loads(_get(url, accept="application/vnd.api+json").decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DutyReferenceError("英国税则响应格式无效。") from exc
    node = payload.get("data") if isinstance(payload, dict) else None
    attrs = node.get("attributes") if isinstance(node, dict) else None
    if (not isinstance(node, dict) or not isinstance(attrs, dict)
            or _response_code(attrs.get("goods_nomenclature_item_id")) != code):
        raise DutyReferenceError("英国税则未返回与输入编码完全一致的项目。")
    relationships = node.get("relationships")
    import_measures = relationships.get("import_measures") if isinstance(relationships, dict) else None
    measure_refs = import_measures.get("data") if isinstance(import_measures, dict) else None
    included = payload.get("included")
    if not isinstance(measure_refs, list) or not isinstance(included, list):
        raise DutyReferenceError("英国税则缺少商品进口措施关系。")
    index = _gb_index(payload)
    out = []
    for ref in measure_refs:
        if not isinstance(ref, dict) or ref.get("type") != "measure" or not ref.get("id"):
            raise DutyReferenceError("英国税则商品进口措施关系格式无效。")
        measure = index.get(f"measure:{ref['id']}")
        if not isinstance(measure, dict):
            raise DutyReferenceError("英国税则商品进口措施详情缺失。")
        attrs = measure.get("attributes") or {}
        if not isinstance(attrs, dict):
            raise DutyReferenceError("英国税则措施属性格式无效。")
        mtype = _gb_related(index, measure, "measure_type")
        geography = _gb_related(index, measure, "geographical_area")
        expression = _gb_related(index, measure, "duty_expression")
        type_attrs = mtype.get("attributes") if isinstance(mtype, dict) else None
        area_attrs = geography.get("attributes") if isinstance(geography, dict) else None
        expression_attrs = expression.get("attributes") if isinstance(expression, dict) else None
        if not isinstance(type_attrs, dict) or not isinstance(area_attrs, dict) or not isinstance(expression_attrs, dict):
            raise DutyReferenceError("英国税则措施关系详情不完整。")
        measure_relationships = measure.get("relationships")
        type_relation = measure_relationships.get("measure_type") if isinstance(measure_relationships, dict) else None
        type_data = type_relation.get("data") if isinstance(type_relation, dict) else None
        type_id = str(type_data.get("id", "")) if isinstance(type_data, dict) else ""
        geography_relation = measure_relationships.get("geographical_area") if isinstance(measure_relationships, dict) else None
        geography_data = geography_relation.get("data") if isinstance(geography_relation, dict) else None
        geography_id = str(geography_data.get("id", "")) if isinstance(geography_data, dict) else ""
        label = str(type_attrs.get("description") or "").strip()
        area = str(area_attrs.get("description") or "").strip()
        raw = str(expression_attrs.get("base") or "").strip()
        base = type_id == "103" and geography_id == "1011"
        if not base and not any(term in label.lower() for term in (
                "anti-dumping", "countervailing", "additional dut", "safeguard")):
            continue
        if base and not area.upper().startswith("ERGA"):
            raise DutyReferenceError("英国税则一般措施地理区域描述与标识不一致。")
        start = str(attrs.get("effective_start_date") or "")[:10]
        end = str(attrs.get("effective_end_date") or "")[:10]
        try:
            start_date = date.fromisoformat(start) if start else None
            end_date = date.fromisoformat(end) if end else None
        except ValueError as exc:
            raise DutyReferenceError("英国税则措施生效日期格式无效。") from exc
        if (start_date and start_date > today) or (end_date and end_date < today):
            continue
        if base:
            rate, specific = _percent(raw)
            date_note = " · ".join(part for part in (f"{start} 起" if start else "", f"{end} 止" if end else "") if part)
            out.append({"label": "Third country duty（第三国一般税率）", "raw": raw,
                        "rate": rate, "specific": specific, "kind": "base", "note": date_note})
        else:
            out.append({"label": f"附加措施候选：{label} · {area}", "raw": raw,
                        "rate": None, "specific": True, "kind": "extra"})
    if not out:
        raise DutyReferenceError("英国税则未返回可识别的第三国税率项目。")
    return out, OFFICIAL["GB"][1].format(code=quote(code))


def _eu(code: str, origin: str, as_of: date) -> tuple[list[dict], str]:
    if origin != "CN":
        return [], OFFICIAL["EU"][1]
    today = as_of.strftime("%Y%m%d")
    list_url = EU_BASE + "measures.jsp?" + urlencode({"Lang": "en", "SimDate": today, "Area": origin,
                                                       "Taric": code, "Offset": "0", "OpCode": "1"})
    opener = build_opener(_NoRedirect, HTTPCookieProcessor(http.cookiejar.CookieJar()))
    page = _get(list_url, accept="text/html,*/*;q=0.8", opener=opener).decode("utf-8", "replace")
    frames = re.findall(r"measures_details\.jsp\?[^'\"]+", page)

    def matches(item):
        # Scope may be carried by the same session. Reject explicit contradictions or duplicate keys.
        params = parse_qs(html.unescape(item).partition("?")[2], keep_blank_values=True)
        ids = params.get("FrameId", [])
        return (len(ids) == 1 and ids[0].startswith(f"taric_{code}_")
                and all(params.get(key, [value]) == [value]
                        for key, value in (("Area", origin), ("Taric", code), ("SimDate", today))))

    exact_frames = [item for item in frames if matches(item)]
    if not exact_frames:
        raise DutyReferenceError("TARIC 未返回该编码的措施明细链接。")
    # Use one exact matching detail frame only. Keep path same-origin and reject malformed provider paths.
    frame = html.unescape(exact_frames[0])
    if not frame.startswith("measures_details.jsp?") or ".." in frame or "\\" in frame:
        raise DutyReferenceError("TARIC 明细链接格式无效，已拒绝读取。")
    detail_url = EU_BASE + frame
    detail = _get(detail_url, accept="text/html,*/*;q=0.8", opener=opener).decode("utf-8", "replace")
    clean = lambda value: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", value))).strip()
    blocks = re.split(r'class="td_measure_description', detail)[1:]
    out = []
    for block in blocks:
        name_match = re.search(r"<table><tr[^>]*><td>(.*?)</td>", block, re.S)
        rate_class = re.search(r'class=["\'][^"\']*duty_rate[^"\']*["\'][^>]*>', block)
        rate_text = ""
        if rate_class:
            cell_start = block.rfind("<td", 0, rate_class.start())
            cell_end = block.find("</td>", rate_class.end())
            if cell_start >= 0 and cell_end >= 0:
                rate_text = clean(block[cell_start:cell_end + 5])
        if not name_match:
            continue
        label = clean(name_match.group(1))
        if not label.startswith("Third country duty"):
            kind = "extra" if any(term in label.lower() for term in ("anti-dumping", "countervailing", "additional dut")) else "other"
            if kind != "other":
                out.append({"label": f"附加措施候选：{label}", "raw": rate_text,
                            "rate": None, "specific": True, "kind": "extra"})
            continue
        raw = rate_text
        rate, specific = _percent(raw)
        out.append({"label": "Third country duty（第三国税率）", "raw": raw,
                    "rate": rate, "specific": specific, "kind": "base"})
    if not out:
        raise DutyReferenceError("TARIC 未返回可识别的第三国税率项目。")
    return out, OFFICIAL["EU"][1]


def lookup(*, code: object, market: str, origin: str = "") -> dict:
    """Fetch a user-requested current official reference; never determine applicability."""
    digits = normalize_code(code)
    market = str(market or "").strip().upper()
    as_of = date.today()
    if market not in OFFICIAL:
        label, source_url = source_info(market, digits)
        return {"supported": False, "market": market, "code": digits, "origin": origin,
                "as_of": as_of.isoformat(), "source": label, "source_url": source_url,
                "candidates": [], "warnings": ["当前市场暂不支持结构化查询；请查看官方税则并手工填写。"]}
    origin = str(origin or "").strip().upper()
    if market == "EU" and not ORIGIN_RE.fullmatch(origin):
        raise DutyReferenceError("欧盟查询必须明确填写两位字母原产地代码。")
    if market == "EU" and origin != "CN":
        return {"supported": False, "market": market, "code": digits, "origin": origin,
                "as_of": as_of.isoformat(), "source": OFFICIAL[market][0],
                "source_url": OFFICIAL[market][1], "candidates": [],
                "warnings": [f"当前欧盟适配器仅能读取 CN 原产地；{origin} 未查询，也未替换为其他原产地。"]}
    if market == "US":
        candidates, url = _us(digits)
        warning = "仅为 USITC Column 1 一般税率参照；附加税、优惠资格和原产地适用性须另行核实。"
    elif market == "GB":
        candidates, url = _gb(digits, as_of)
        warning = "仅列第三国一般税率与适用范围未自动确定的措施；优惠资格、原产地和出口商分档须核实。"
    else:
        candidates, url = _eu(digits, origin, as_of)
        warning = "按本次明确填写的原产地及当前日期查询；附加、复合或非从价项目不会合并为基础税率。"
    return {"supported": True, "market": market, "code": digits, "origin": origin,
            "as_of": as_of.isoformat(), "source": source_info(market, digits)[0], "source_url": url,
            "candidates": candidates, "warnings": [warning]}


def unique_plain_base(reference: dict) -> Decimal | None:
    """Only expose a candidate for manual review when exactly one plain base exists."""
    bases = [item for item in reference.get("candidates", []) if item.get("kind") == "base"]
    if len(bases) != 1:
        return None
    item = bases[0]
    return item.get("rate") if item.get("rate") is not None and not item.get("specific") else None
