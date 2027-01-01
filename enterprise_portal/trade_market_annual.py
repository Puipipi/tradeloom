"""A single target market and attributed sales series, separate from invoice data."""
import re
from collections import defaultdict
from decimal import Decimal
from fractions import Fraction
from statistics import median, quantiles
from typing import NamedTuple
from unicodedata import normalize

from django import forms
from django.utils import timezone

from .trade_forms import CURRENCIES, text
from .trade_market_sample import _undisclosed, _percent


class Observation(NamedTuple):
    year: int
    currency: str
    traits: tuple
    listed: bool
    quantity: int | None
    price: Decimal | None


class AnnualSample(forms.Form):
    annual_market = text("目标国家或地区（每批一个）", size=80)
    annual_source = text("可复核来源（系列名称、版次与页码或表号）")
    annual_scope = text("统一品类、规格、渠道及成交单价口径（含税、运费、折扣等）")
    annual_unit = forms.ChoiceField(label="统一销售单位", choices=[("", "请选择")] + [(s, s) for s in "件卷套包"])
    annual_rows = forms.CharField(label="年度样本（九列，不含表头）", max_length=16000, strip=False,
                                  widget=forms.Textarea(attrs={"rows": 5, "spellcheck": "false"}))
    annual_confirm = forms.BooleanField(label="已核对同一目标市场和来源系列，各年均为完整自然年，抽样范围、规格及计价口径可比，逐行去重并区分实销与标价。")

    def clean(self):
        data = super().clean()
        for key in ("annual_market", "annual_source", "annual_scope"):
            if key in data and _undisclosed(data[key]):
                self.add_error(key, "请填写可核对的真实口径。")
        if data.get("annual_confirm") and self.data.get("annual_confirm") != "on":
            self.add_error("annual_confirm", "请先核对样本。")
        return data

    def clean_annual_rows(self):
        rows, seen = [], set()
        current_year = timezone.localdate().year
        for n, raw in enumerate(self.cleaned_data["annual_rows"].splitlines(), 1):
            if not raw.strip():
                continue
            if len(rows) == 100:
                raise forms.ValidationError("请缩小范围，每批最多 100 行。")
            cells = [normalize("NFKC", c).strip() for c in raw.split("\t")]
            if len(cells) != 9 or any(not c or len(c) > 60 or not c.isprintable() for c in cells):
                raise forms.ValidationError(f"第 {n} 行请用制表符分隔九列，每格 1 至 60 字。")
            year, reference, color, motif, style, currency, kind, qty, price = cells
            if not re.fullmatch("[0-9]{4}", year) or not 2000 <= int(year) < current_year:
                raise forms.ValidationError(f"第 {n} 行请填 2000 年起已结束的自然年。")
            key = year, reference.casefold()
            if _undisclosed(reference) or key in seen:
                raise forms.ValidationError(f"第 {n} 行请核对年内唯一的样本编号。")
            seen.add(key)
            if currency not in CURRENCIES or kind not in ("成交", "标价"):
                raise forms.ValidationError(f"第 {n} 行请核对币种及证据类型。支持 {'、'.join(CURRENCIES)}。")
            if qty != "-" and not re.fullmatch("[0-9]{1,9}", qty):
                raise forms.ValidationError(f"第 {n} 行实销量应为至多九位非负整数，未知填 -。")
            if price != "-" and (not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,6})?", price) or Decimal(price) <= 0):
                raise forms.ValidationError(f"第 {n} 行单价请填正数，整数至多九位、小数至多六位；未知填 -。")
            quantity = None if qty == "-" else int(qty)
            if kind == "标价" and (qty != "-" or price == "-"):
                raise forms.ValidationError(f"第 {n} 行标价须有挂牌价，实销量填 -，不参与成交统计。")
            if kind == "成交" and not quantity and price != "-":
                raise forms.ValidationError(f"第 {n} 行没有明确的正销量，成交单价请填 -。")
            rows.append(Observation(int(year), currency, (color, motif, style), kind == "标价",
                                    quantity, None if price == "-" else Decimal(price)))
        if not rows:
            raise forms.ValidationError("请至少提供一行年度样本。")
        return rows


def _prices(rows):
    # One observation per sold line. Never replicate a price by its volume.
    sold = [row for row in rows if row.quantity]
    prices = [row.price for row in sold if row.price is not None]
    result = dict(n=len(prices), missing=len(sold) - len(prices), low=None)
    if len(prices) >= 4 and not result["missing"]:
        low, _, high = quantiles(prices, n=4, method="inclusive")
        middle = median(prices)
        # Interpolation can produce eight decimal places from six-place prices.
        result.update(low=low, middle=middle, high=high,
                      band=" 至 ".join(format(v.normalize(), "f") for v in (low, high)),
                      midpoint=format(middle.normalize(), "f"))
    return result


def _distribution(rows, index, total):
    buckets = defaultdict(list)
    for row in rows:
        buckets[row.traits[index]].append(row)
    if any(_undisclosed(label) for label in buckets):
        return None
    entries = {}
    for label, samples in buckets.items():
        qty = sum(row.quantity for row in samples)
        ratio = Fraction(qty, total)
        entries[label] = dict(label=label, qty=qty, share=_percent(ratio), ratio=ratio, **_prices(samples))
    return entries


def annual_groups(rows):
    cohorts = defaultdict(list)
    for row in rows:
        cohorts[row.year, row.currency].append(row)
    result, history = [], {}
    for (year, currency), batch in sorted(cohorts.items()):
        actual = [r for r in batch if not r.listed]
        group = dict(year=year, currency=currency, listed=len(batch)-len(actual), actual=len(actual),
                     known=sum(r.quantity is not None for r in actual), dimensions=[], low=None)
        result.append(group)
        if not actual:
            group["reason"] = "仅有标价"
        elif group["known"] != len(actual):
            group["reason"] = "销量不全"
        else:
            total = sum(r.quantity for r in actual)
            if not total:
                group["reason"] = "没有正销量"
        if "reason" in group:
            continue
        group.update(total=total, **_prices(actual))
        for index, title in enumerate(("颜色", "图案", "风格")):
            dimension = dict(title=title)
            group["dimensions"].append(dimension)
            entries = _distribution(actual, index, total)
            if not entries:
                dimension["reason"] = title + "未披露，暂不排名或比较"
                continue
            ordered = sorted(entries.values(), key=lambda item: -item["qty"])
            leaders = [item for item in ordered if item["qty"] == ordered[0]["qty"]]
            if len(entries) > 1:
                for item in leaders:
                    item["leader"] = "并列领先" if len(leaders) > 1 else "领先"
            dimension.update(rows=ordered, single=len(entries) == 1)
            history[year, currency, index] = entries, total
            prior = history.get((year-1, currency, index))
            if not prior:
                dimension["note"] = "无可比上年"
            elif entries.keys() != prior[0].keys():
                dimension["note"] = title + "取值不同，不作同比"
            elif len(entries) > 1:
                for label, item in entries.items():
                    prev = prior[0][label]
                    change = item["ratio"] - prev["ratio"]
                    item.update(previous=prev["qty"], previous_total=prior[1], previous_share=prev["share"],
                                direction="上升" if change > 0 else "下降" if change < 0 else "",
                                points=_percent(abs(change)))
    return sorted(result, key=lambda group: (-group["year"], group["currency"]))
