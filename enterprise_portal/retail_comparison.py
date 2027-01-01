"""Explicit multi-store intake using the existing single-host page reader."""
import time

from django.core.exceptions import ValidationError
from django.utils import timezone

from .retail_pages import PublicPageForm, _product_url, _read_price_group, reader


def compare_stores(text, permission, missing_basis):
    if permission != "on":
        raise ValidationError("请先确认有权读取每一行的公开商品页。")
    if len(text) > 3500:
        raise ValidationError("本批最多 5 行，共 3500 字符。")
    lines = [(i, s) for i, s in enumerate(text.splitlines(), 1) if s.strip()]
    if not 1 <= len(lines) <= 5:
        raise ValidationError("请逐行填写，本批合计最多 5 个网址。")

    # Validate every row before the first resolution. Do not echo rejected input.
    groups, seen = {}, set()
    observed = timezone.localdate()
    for index, line in lines:
        cells = [cell.strip() for cell in line.split("\t")]
        if len(cells) != 5 or not all(c and c.isprintable() for c in cells):
            raise ValidationError(f"第 {index} 行请用制表符分隔五列，不可留空。")
        market, store, unit, count, raw = cells
        form = PublicPageForm(dict(market=market, store=store, unit=unit, count=count,
                                   urls=raw, allow=permission))
        if (not form.is_valid() or missing_basis(store, unit) or missing_basis(market, unit)
                or any(value.startswith(("=", "+", "-", "@")) for value in (market, store, unit))):
            raise ValidationError(f"第 {index} 行请核对市场、店铺、单位、包装数量和网址长度。")
        try:
            url, _, host = _product_url(raw)
        except reader.SitemapFailure:
            raise ValidationError(f"第 {index} 行网址未读取，请使用不含参数的公开 HTTPS 商品网址。") from None
        if url in seen:
            raise ValidationError(f"第 {index} 行网址重复，请核对归属后只保留一行。")
        seen.add(url)
        groups.setdefault(host, []).append((index, raw, dict(form.cleaned_data, observed=observed)))

    # One overall deadline. Preserve source row numbers even with interleaved sites.
    deadline = time.monotonic() + 15
    offers, notes = [], []
    for entries in groups.values():
        if time.monotonic() >= deadline:
            notes.append("读取超时，停止本批读取。")
            break
        rows, messages, stopped = _read_price_group(entries, deadline)
        offers.extend(rows)
        notes.extend(messages)
        if stopped:
            break
    return sorted(offers, key=lambda pair: pair[0]), notes
