"""Read embedded offers from saved files or an explicit owner-requested public batch."""
import csv
from datetime import date, datetime
from decimal import Decimal
from html.parser import HTMLParser
from io import StringIO
import json
import re
import time
from urllib.parse import urljoin, urlsplit

from django import forms
from django.core.exceptions import ValidationError
from django.utils import timezone

from workbench.prospecting import pages
from . import owner_sitemap_monitor as reader
from .trade_forms import CURRENCIES


class PageForm(forms.Form):
    observed=forms.DateField(label="实际查看日期",widget=forms.DateInput(attrs={"type":"date"}))
    market=forms.CharField(label="市场",max_length=60)
    store=forms.CharField(label="同一家店铺",max_length=100)
    unit=forms.CharField(label="比较单位，如卷",max_length=16)
    count=forms.DecimalField(label="每包数量",max_digits=15,decimal_places=6,min_value=Decimal(".000001"))

    def clean_observed(self):
        day=self.cleaned_data["observed"]
        if day>timezone.localdate():
            raise forms.ValidationError("不能选择未来日期。")
        return day


class ProductScripts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.blocks=[]
        self.collect=False

    def handle_starttag(self,tag,attrs):
        if tag=="script":
            media=(dict(attrs).get("type") or "").split(";")[0].strip().lower()
            self.collect=media=="application/ld+json"

    def handle_data(self,data):
        if self.collect:
            self.blocks.append(data)

    def handle_endtag(self,tag):
        if tag=="script":
            self.collect=False


def products(data):
    queue=[data]
    while queue:
        obj=queue.pop()
        if isinstance(obj,list):
            queue.extend(reversed(obj))
        elif isinstance(obj,dict):
            if obj.get("@type")=="Product":
                yield obj
            else:
                for field in ("@graph","itemListElement","item","mainEntity","hasVariant"):
                    if field in obj:
                        queue.append(obj[field])


def field(value):
    if isinstance(value,str):
        return " ".join(value.split())
    return ""


_VALIDITY = ("validFrom", "validThrough", "priceValidUntil")
_AMBIGUOUS = object()
_QUOTE_FIELDS = frozenset(("@type", "sku", "name", "size", "color", "offers", "price", "priceCurrency", "url", "availability"))
_DAY = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
_STAMP = re.compile(_DAY + r"T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?"
                    r"(?:Z|[+-](?:(?:0[0-9]|1[0-3]):[0-5][0-9]|14:00))")


def _price_document(block):
    def fields(pairs):
        result = {}
        for key, value in pairs:
            # Preserve ambiguity on this object without discarding unrelated variants.
            if key in _QUOTE_FIELDS and key in result:
                result[_AMBIGUOUS] = True
            result[key] = None if key in _VALIDITY and key in result else value
        return result
    return json.loads(block, parse_float=str, parse_int=str, object_pairs_hook=fields)


def _check_validity(offer, observed):
    for key in _VALIDITY:
        if key not in offer:
            continue
        raw = field(offer[key])
        moment = None
        try:
            if re.fullmatch(_DAY, raw):
                day = date.fromisoformat(raw)
            elif key != "priceValidUntil" and _STAMP.fullmatch(raw) and not raw.endswith("-00:00"):
                moment = timezone.localtime(datetime.fromisoformat(raw.replace("Z", "+00:00")))
                day = moment.date()
            else:
                raise ValueError
        except (ValueError, OverflowError):
            raise ValueError("有效期不明确，请人工核对日期和时区") from None
        if key == "validFrom" and observed < day:
            raise ValueError("查看时尚未生效")
        if key != "validFrom" and observed > day:
            raise ValueError("查看时已过期")
        # Observations have day precision. A timed bound must cover the whole
        # local observation day, including for a previously saved page.
        if moment is not None and day == observed:
            if key != "validFrom" or moment.fold or moment.time() != datetime.min.time():
                raise ValueError("有效期在查看日内变化，请人工核对查看时刻")


def offer_row(product,meta,source):
    offer=product.get("offers")
    if isinstance(offer,list) and len(offer)==1:
        offer=offer[0]
    if not isinstance(offer,dict) or offer.get("@type")!="Offer":
        raise ValueError("缺少唯一明确的报价")
    if _AMBIGUOUS in product or _AMBIGUOUS in offer:
        raise ValueError("商品或报价字段重复，请人工核对")
    _check_validity(offer, meta["observed"])
    for item in (product, offer):
        if "availability" not in item:
            continue
        status = item["availability"]
        if isinstance(status, dict):
            status = status.get("@id")
        label = field(status).rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1].casefold()
        if label in {"outofstock", "soldout", "discontinued"}:
            raise ValueError("标明缺货、售罄或停售，未采用所列价格")
        if label not in {"instock", "limitedavailability", "onlineonly", "instoreonly"}:
            raise ValueError("供货状态待核实，请人工核对")
    price=str(offer.get("price"))
    currency=field(offer.get("priceCurrency")).upper()
    if not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,6})?",price) or Decimal(price)<=0 or currency not in CURRENCIES:
        raise ValueError("价格或币种不明确")
    sku=field(product.get("sku"))
    spec=" · ".join(field(product.get(key)) for key in ("name","size","color") if field(product.get(key)))
    if not sku or not spec:
        raise ValueError("缺少商品编号或规格")
    row=[meta["observed"].isoformat(),meta["market"],meta["store"],sku,spec,currency,
         meta["unit"],format(meta["count"],"f"),price,source]
    if any(re.search(r"[\x00-\x1f\ud800-\udfff]|^[=+@-]",cell) for cell in row):
        raise ValueError("含异常字符，请手工核对")
    return row


def extract(files,meta):
    if not 1<=len(files)<=10 or sum(f.size for f in files)>5*1024*1024:
        raise forms.ValidationError("一次选择 1 至 10 个文件，合计不超过 5 MB。")
    out=StringIO()
    writer=csv.writer(out,lineterminator="\n")
    notes=[]
    count=0
    for upload in files:
        name=upload.name
        ext=name.rsplit(".",1)[-1].lower()
        if ext not in ("html","htm","json","jsonld"):
            raise forms.ValidationError("请选择保存的 HTML、JSON 或 JSON-LD 文件。")
        try:
            raw=upload.read().decode("utf-8-sig")
            if ext in ("html","htm"):
                parser=ProductScripts()
                parser.feed(raw)
                parser.close()
                blocks=parser.blocks
            else:
                blocks=[raw]
        except (ValueError,AssertionError):
            notes.append(f"{name} 无法读取，请选 UTF-8 格式。")
            continue
        if len(blocks)>250:
            raise forms.ValidationError("商品信息块太多，请缩小批次。")
        found=0
        for block in blocks:
            try:
                data=_price_document(block)
            except (RecursionError,ValueError):
                notes.append(f"{name} 有一段商品信息格式异常。")
                continue
            for product in products(data):
                found+=1
                count+=1
                if count>100:
                    raise forms.ValidationError("识别到超过 100 款，请分批选择文件。")
                try:
                    writer.writerow(offer_row(product,meta,name))
                except ValueError as exc:
                    notes.append(f"{name} 第 {found} 款未带入，{exc}。")
        if not found:
            notes.append(f"{name} 未找到标准商品信息。")
    if out.tell()>80000:
        raise forms.ValidationError("提取结果太长，请减少文件数后重试。")
    return out.getvalue(),notes


class PublicPageForm(PageForm):
    observed = None  # Set from the service clock, never backdate a fresh observation.

    def clean(self):
        data = super().clean()
        if self.data.get(self.add_prefix("allow")) != "on":
            raise forms.ValidationError("请先确认有权读取这些公开商品页。")
        text = self.data.get(self.add_prefix("urls"), "")
        lines = [s.strip() for s in text.splitlines() if s.strip()]
        if not lines or len(lines) > 5 or len(text) > 2510:
            raise forms.ValidationError("请每行填写一个商品网址，最多 5 个，每个不超过 500 字符。")
        data.update(urls=lines, observed=timezone.localdate())
        return data


def _product_url(value):
    # Direct product paths only. Never accept user info, query tokens or encoded paths.
    if (len(value) > 500 or not re.fullmatch(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9._~/-]+", value)
            or set(value.split("/")) & {".", ".."} or not pages.safe_url(value)):
        raise reader.SitemapFailure("invalid_product_url")
    origin, host = reader.canonical_origin("https://" + urlsplit(value).netloc)
    return reader._same_origin_url(value, origin), origin, host


def _single_offer(body, meta, url):
    text = body.decode("utf-8-sig")
    page = pages.PageParser(url)
    page.feed(text)
    page.close()
    if pages.challenge_document(page.document()) or (
            page.title.strip().lower().startswith("just a moment") and "/cdn-cgi/challenge-platform/" in text):
        raise pages.ChallengeError()
    parser = ProductScripts()
    parser.feed(text)
    parser.close()
    if len(parser.blocks) > 250:
        raise ValidationError("商品信息块过多，请改用单品页。")
    found = None
    for block in parser.blocks:
        for product in products(_price_document(block)):
            if found is not None:
                raise ValidationError("存在多个商品，请改用单一款式的商品页。")
            found = product
    if found is None:
        raise ValidationError("未找到标准商品信息，请核对后改用文件或表格。")
    try:
        row = offer_row(found, meta, url)
    except ValueError as exc:
        raise ValidationError(str(exc)) from None
    offer = found["offers"]
    for item in (found, offer[0] if isinstance(offer, list) else offer):
        ref = item.get("url")
        if ref and (not isinstance(ref, str) or urljoin(url, ref).split("#", 1)[0] != url):
            raise ValidationError("商品链接不一致，请核对来源。")
    return row


def public_prices(meta):
    """One authorized host, one pinned address, no automatic retries or navigation."""
    entries = ((i, raw, meta) for i, raw in enumerate(meta["urls"], 1))
    offers, notes, _ = _read_price_group(entries, time.monotonic() + 15)
    return offers, notes


def _read_price_group(entries, deadline):
    """An early stop applies to the whole operation, including later hosts."""
    pinned_host = None
    visited = set()
    offers, notes = [], []
    for index, raw, meta in entries:
        label = f"第 {index} 行"
        try:
            url, origin, host = _product_url(raw)
        except reader.SitemapFailure:
            notes.append(label + "网址未读取，请使用不含参数的公开 HTTPS 商品网址。")
            continue
        if pinned_host and pinned_host != host:
            notes.append(label + "与首个有效网址属于不同域名，请分批核对。")
            continue
        if url in visited:
            notes.append(label + "网址重复，未再次读取。")
            continue
        visited.add(url)
        if not pinned_host:
            try:
                pin = reader._resolve_public(host, reader.MAX_DNS_SECONDS)
            except reader.SitemapFailure:
                notes.append(label + "无法确认公开地址，停止本批读取。")
                break
            pinned_host = host
        try:
            status, headers, body = reader._request(url, origin, host, pin, None, deadline, 1024 * 1024)
            if status in (401, 403, 429, 503) or headers.get("cf-mitigated", "").strip().lower() == "challenge":
                raise pages.ChallengeError()
            if 300 <= status < 400:
                raise reader.SitemapFailure("site_redirect_refused")
            if status != 200:
                notes.append(f"{label}读取失败（HTTP {status}）。")
                continue
            if headers.get("content-type", "").split(";")[0].strip().lower() != "text/html":
                notes.append(label + "不是 HTML 商品页。")
                continue
            body = reader._bounded_body(url, headers, body, 1024 * 1024)
            offers.append((index, _single_offer(body, meta, url)))
        except pages.ChallengeError:
            notes.append(label + "遇到访问限制或验证，停止本批读取，请勿尝试绕过。")
            break
        except reader.SitemapFailure as exc:
            if exc.code == "site_check_timeout":
                notes.append(label + "读取超时，停止本批读取。")
                break
            reason = {"site_redirect_refused": "拒绝重定向，请核实最终商品网址。",
                      "sitemap_response_too_large": "页面超过读取上限。",
                      "sitemap_decompression_limit": "页面超过读取上限。"}
            notes.append(label + reason.get(exc.code, "无法读取，请核对网址或使用已保存的文件。"))
        except ValidationError as exc:
            notes.append(label + exc.messages[0])
        except (ValueError, RecursionError, AssertionError, LookupError):
            notes.append(label + "无法解析 UTF-8 网页或标准商品信息。")
    else:
        return offers, notes, False
    return offers, notes, True
