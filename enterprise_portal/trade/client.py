"""Credential-free UN Comtrade public-preview client.

Provider requests contain only fixed trade query fields: HS6, period, reporter,
partner and flow. Owner names, SKU identifiers, prices and other private catalog
data never leave the application.
"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date

logger = logging.getLogger(__name__)

BASE = "https://comtradeapi.un.org"
PREVIEW_PATH = "/public/v1/preview/C/A/HS"
TIMEOUT = 8
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MIN_INTERVAL = 1.05
PREVIEW_ROW_LIMIT = 500
RETRIES = 0
PARTNER_WORLD = 0
PARTNER_CHINA = 156

# EU is explicitly the five-country aggregation used by PR #27, not all EU
# member states. France is Comtrade reporter 251; 250 is not present there.
MARKET_REPORTERS: dict[str, tuple[int, ...]] = {
    "US": (842,),
    "EU": (276, 251, 380, 724, 528),
    "GB": (826,),
    "JP": (392,),
    "AU": (36,),
    "HK": (344,),
}
MARKET_ORDER = ("US", "EU", "GB", "JP", "AU", "HK")
REPORTER_LABEL = {
    842: "美国", 276: "德国", 251: "法国", 380: "意大利", 724: "西班牙",
    528: "荷兰", 826: "英国", 392: "日本", 36: "澳大利亚", 344: "中国香港",
    156: "中国",
}
_HS6 = re.compile(r"^\d{6}$")


class TradeError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def normalize_hs6(raw: object) -> str | None:
    """Extract the common prefix of one code, never digits from free text or a list."""
    text = str(raw or "").strip().translate(str.maketrans("ＨＳｈｓ．－：　", "HShs.-: "))
    text = re.sub(r"[ \u00a0\u202f]+", " ", text)
    text = re.sub(r"^hs(?:6(?=[: ])| *(?:code|编码))? *[:-]? *", "", text, flags=re.I)
    # Accept contiguous national extensions without imposing a country-specific length.
    # Grouped HS6 is 4+2 or 2+2+2. A separate full code cannot be an extension.
    groups = re.split(r"[. -]", text)
    if not all(part.isdecimal() for part in groups):
        return None
    if len(groups[0]) >= 6:
        prefix, suffix = groups[0], groups[1:]
    else:
        count = 2 if len(groups[0]) == 4 else 3
        prefix, suffix = "".join(groups[:count]), groups[count:]
        if len(prefix) != 6 or any(len(part) != 2 for part in groups[1:count]):
            return None
    # Three pairs after a complete number, or a delimiter change before a second
    # grouped code, can signal two pasted identifiers rather than a single code.
    if sum(map(len, suffix)) >= 6 and (len(groups[0]) >= 6 or len(set(re.findall(r"[. -]", text))) > 1):
        return None
    if suffix and (len(suffix[-1]) not in (2, 4) or any(len(part) != 2 for part in suffix[:-1])):
        return None
    return "".join(str(int(c)) for c in prefix[:6])


def market_label(code: str) -> str:
    if code == "EU":
        return "欧盟（德法意西荷）"
    reporters = MARKET_REPORTERS.get(code, ())
    return REPORTER_LABEL.get(reporters[0], code) if len(reporters) == 1 else code


def default_years(lookback: int, today: date | None = None) -> list[int]:
    latest = (today or date.today()).year - 1
    count = max(1, min(int(lookback or 3), 5))
    return [latest - offset for offset in range(count)]


_lock = threading.Lock()
_last_call = 0.0


def _throttle() -> None:
    global _last_call
    with _lock:
        delay = MIN_INTERVAL - (time.monotonic() - _last_call)
        if delay > 0:
            time.sleep(delay)
        _last_call = time.monotonic()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, msg, headers, fp)


def _get(url: str) -> dict:
    headers = {"User-Agent": "TradeLoom/1.0 (public demand lookup)", "Accept": "application/json"}
    request = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=TIMEOUT) as response:
            raw_bytes = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw_bytes) > MAX_RESPONSE_BYTES:
                raise TradeError("trade_response_too_large")
            raw = raw_bytes.decode("utf-8", "strict")
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise TradeError("trade_rate_limited", f"HTTP {exc.code}") from exc
        if exc.code == 400:
            raise TradeError("trade_bad_request", f"HTTP {exc.code}") from exc
        raise TradeError("trade_unavailable", f"HTTP {exc.code}") from exc
    except TradeError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError) as exc:
        raise TradeError("trade_unavailable", type(exc).__name__) from exc
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise TradeError("trade_unavailable", "invalid_json") from exc
    if not isinstance(payload, dict):
        raise TradeError("trade_unavailable", "invalid_shape")
    return payload


def _query(**params: object) -> str:
    values = {key: value for key, value in params.items() if value not in (None, "", ())}
    return urllib.parse.urlencode(values, safe=",")


def _integer(value: object) -> int:
    # JSON booleans and fractional dimensions must not become valid observation keys.
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        raise ValueError("expected a whole number")
    return int(value)


def _number(value: object) -> float | None:
    try:
        if value is None or value == "":
            return None
        if isinstance(value, bool):
            raise ValueError("expected a numeric value")
        number = float(value)
        if not math.isfinite(number):
            raise TradeError("trade_invalid_response", "non_finite_number")
        return number
    except (TypeError, ValueError, OverflowError) as exc:
        raise TradeError("trade_invalid_response", "invalid_number") from exc


def _row(item: dict, hs6: str, year: int, reporters: set[int], flow: str) -> dict | None:
    command = str(item.get("cmdCode") or "")
    if command != hs6:
        raise TradeError("trade_invalid_response", "wrong_hs6")
    try:
        reporter_raw = item.get("reporterCode")
        partner_raw = item.get("partnerCode")
        period_raw = str(item.get("period") or "")
        if not re.fullmatch(r"\d{4}", period_raw):
            raise ValueError("invalid dimension type")
        reporter = _integer(reporter_raw)
        partner = _integer(partner_raw)
        period = int(period_raw)
    except (TypeError, ValueError):
        raise TradeError("trade_invalid_response", "invalid_dimensions") from None
    if reporter not in reporters or partner not in {PARTNER_WORLD, PARTNER_CHINA} or period != year:
        raise TradeError("trade_invalid_response", "unexpected_dimensions")
    returned_flow = str(item.get("flowCode") or "").upper()
    if returned_flow != flow:
        raise TradeError("trade_invalid_response", "wrong_flow")
    primary_value = _number(item.get("primaryValue"))
    return {
        "hs6": hs6,
        "reporter_code": reporter,
        "reporter_name": REPORTER_LABEL.get(reporter, str(item.get("reporterDesc") or ""))[:80],
        "partner_code": partner,
        "partner_name": ("世界" if partner == PARTNER_WORLD else "中国" if partner == PARTNER_CHINA
                         else str(item.get("partnerDesc") or ""))[:80],
        "flow": returned_flow[:2],
        "period": period,
        # A provider null is not an observed zero. Keep explicit zero intact and
        # let coverage/advice distinguish missing values from no imports.
        "primary_value": None if primary_value is None else round(primary_value, 2),
        "net_wgt": _number(item.get("netWgt")),
        "qty": _number(item.get("qty")),
        "qty_unit": str(item.get("qtyUnitAbbr") or "")[:16],
        "source": "UN Comtrade",
    }


def fetch(hs6: str, year: int, reporters: tuple[int, ...], *, partners=(PARTNER_WORLD, PARTNER_CHINA), flow="M") -> list[dict]:
    """Fetch one HS6 and year through the fixed, unauthenticated preview endpoint."""
    if not _HS6.fullmatch(str(hs6)) or not 1990 <= int(year) <= date.today().year:
        raise TradeError("invalid_arguments")
    if not reporters or any(not isinstance(code, int) or code < 0 for code in reporters):
        raise TradeError("invalid_arguments")
    known_reporters = {code for values in MARKET_REPORTERS.values() for code in values}
    if not set(reporters) <= known_reporters:
        raise TradeError("invalid_arguments")
    if tuple(sorted(set(partners))) != tuple(sorted(set((PARTNER_WORLD, PARTNER_CHINA)))):
        raise TradeError("invalid_arguments")
    if flow != "M":
        raise TradeError("invalid_arguments")
    params = _query(
        reporterCode=",".join(str(code) for code in reporters),
        period=int(year), partnerCode="0,156", cmdCode=hs6, flowCode="M", clCode="HS",
    )
    url = f"{BASE}{PREVIEW_PATH}?{params}"
    last_error = None
    for attempt in range(RETRIES + 1):
        _throttle()
        try:
            payload = _get(url)
            break
        except TradeError as exc:
            last_error = exc
            if exc.code not in {"trade_rate_limited", "trade_unavailable"} or attempt >= RETRIES:
                raise
            time.sleep(1.5 * (attempt + 1))
    else:
        raise last_error or TradeError("trade_unavailable")
    data = payload.get("data") or []
    if not isinstance(data, list):
        raise TradeError("trade_unavailable", "invalid_data")
    count_value = payload.get("count")
    try:
        count = _integer(count_value) if count_value is not None else len(data)
    except (TypeError, ValueError):
        raise TradeError("trade_invalid_response", "invalid_count") from None
    if count < len(data):
        raise TradeError("trade_invalid_response", "count_mismatch")
    if len(data) >= PREVIEW_ROW_LIMIT or count >= PREVIEW_ROW_LIMIT or count > len(data):
        raise TradeError("trade_truncated", "preview_limit")
    allowed_reporters = set(reporters)
    rows = []
    identities = set()
    for item in data:
        if not isinstance(item, dict):
            raise TradeError("trade_invalid_response", "invalid_row")
        row = _row(item, hs6, int(year), allowed_reporters, flow)
        identity = (row["reporter_code"], row["partner_code"], row["flow"], row["period"])
        if identity in identities:
            raise TradeError("trade_duplicate_rows", "conflicting_or_repeated_dimensions")
        identities.add(identity)
        rows.append(row)
    return rows
