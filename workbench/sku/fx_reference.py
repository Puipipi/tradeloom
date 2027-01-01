"""On-demand, labelled reference FX quotes for owner cost previews."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
from http.client import HTTPException
import json
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
import re


_CURRENCY = re.compile(r"^[A-Z]{3}$")
_MAX_RESPONSE_BYTES = 4096
_TIMEOUT_SECONDS = 5
_ENDPOINT = "https://api.frankfurter.dev/v2/rate/{base}/{quote}"


class FxReferenceError(ValueError):
    """The public provider did not return a valid reference quote."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise FxReferenceError("汇率服务返回了重复字段。")
        result[key] = value
    return result


def fetch_reference_rate(base: str, quote: str) -> dict:
    """Fetch one currency pair from the fixed HTTPS provider, without redirects."""
    if not isinstance(base, str) or not _CURRENCY.fullmatch(base):
        raise FxReferenceError("售价币种格式无效，无法查询参考汇率。")
    if not isinstance(quote, str) or not _CURRENCY.fullmatch(quote):
        raise FxReferenceError("目标币种格式无效，无法查询参考汇率。")
    if base == quote:
        raise FxReferenceError("相同币种不需要查询参考汇率。")

    return _fetch_pair(base, quote, date.today(), dated=False)


def _fetch_pair(base, quote, today, *, dated):
    url = _ENDPOINT.format(base=base.lower(), quote=quote.lower())
    if dated:
        url += "?date=" + today.isoformat()
    request = Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        response = build_opener(_NoRedirect).open(request, timeout=_TIMEOUT_SECONDS)
        with response:
            if response.geturl() != url:
                raise FxReferenceError("汇率服务地址发生跳转，已拒绝读取。")
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
    except FxReferenceError:
        raise
    except (HTTPError, URLError, TimeoutError, OSError, HTTPException) as exc:
        raise FxReferenceError("汇率服务暂时不可用，请稍后重试或手动填写汇率。") from exc

    if len(raw) > _MAX_RESPONSE_BYTES:
        raise FxReferenceError("汇率服务响应过大，已拒绝读取。")
    try:
        payload = json.loads(raw.decode("utf-8"), parse_float=Decimal,
                             parse_int=Decimal, object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, json.JSONDecodeError, InvalidOperation) as exc:
        raise FxReferenceError("汇率服务响应格式无效。") from exc
    if not isinstance(payload, dict) or set(payload) != {"date", "base", "quote", "rate"}:
        raise FxReferenceError("汇率服务字段不符合预期。")
    if payload["base"] != base or payload["quote"] != quote:
        raise FxReferenceError("汇率服务返回的币种与请求不一致。")
    observed = payload["date"]
    if not isinstance(observed, str):
        raise FxReferenceError("汇率服务日期无效。")
    try:
        if date.fromisoformat(observed).isoformat() != observed:
            raise ValueError
    except ValueError as exc:
        raise FxReferenceError("汇率服务日期无效。") from exc
    rate = payload["rate"]
    if not isinstance(rate, Decimal) or not rate.is_finite() or rate <= 0:
        raise FxReferenceError("汇率服务必须返回有限且大于零的数值。")
    if (len(rate.as_tuple().digits) > 24 or not -18 <= rate.as_tuple().exponent <= 18
            or not -12 <= rate.adjusted() <= 12):
        raise FxReferenceError("汇率服务返回的数值超出可用范围。")
    try:
        with localcontext() as context:
            context.prec = 24
            rate = rate.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise FxReferenceError("汇率服务返回的精度超出可用范围。") from exc
    if rate <= 0:
        raise FxReferenceError("汇率精度不足，无法安全用于测算。")
    if date.fromisoformat(observed) > today:
        if dated:
            raise FxReferenceError("指定本机日期后仍返回未来汇率，请核对电脑日期或手工填写。")
        # The provider may have rolled over before this computer. Never accept a future quote.
        return _fetch_pair(base, quote, today, dated=True)
    return {"base": base, "quote": quote, "rate": rate, "date": observed,
            "source": "Frankfurter（参考汇率）"}
