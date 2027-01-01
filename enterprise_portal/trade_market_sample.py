"""One user-attributed sample, independent of order, invoice and retail price records."""
from collections import defaultdict
from fractions import Fraction
import re
from unicodedata import normalize

from django import forms
from django.utils import timezone

from .trade_forms import date, text


DIMENSIONS = ("品类", "风格", "材质", "颜色", "档次")


def _undisclosed(value):
    return normalize("NFKC", value).strip().casefold() in {
        "-", "—", "?", "未知", "未披露", "未提供", "unknown", "n/a", "not provided",
    }


class MarketSample(forms.Form):
    source = text("来源与可复核出处（如公开报告名称、版次及页码）")
    coverage = text("样本范围和统一规格（如同一渠道、每卷 5 米）")
    start = date("统计开始")
    end = date("统计结束（含当天）")
    samples = forms.CharField(label="市场样本（不含表头）", max_length=16000, strip=False,
                              widget=forms.Textarea(attrs={"rows": 5, "spellcheck": "false"}))
    comparable = forms.BooleanField(required=False, label=(
        "如填销量，已核对来自上述同一来源、期间和渠道的实际售出量，规格和计量口径可比，无重复"))

    def clean_samples(self):
        rows, seen, units = [], set(), set()
        for n, raw in enumerate(self.cleaned_data["samples"].splitlines(), 1):
            if not raw.strip():
                continue
            if len(rows) >= 100:
                raise forms.ValidationError("每次最多分析 100 行，请缩小样本范围。")
            cells = [normalize("NFKC", value).strip() for value in raw.split("\t")]
            if len(cells) != 9 or any(not v or len(v) > 60 or not v.isprintable() for v in cells):
                raise forms.ValidationError(f"第 {n} 行请用制表符分隔九列，每格 1 至 60 字。")
            region, sku, *traits, unit, amount = cells
            if _undisclosed(region) or _undisclosed(sku):
                raise forms.ValidationError(f"第 {n} 行请核实地区和样品编号，不能用未知或占位符代替。")
            key = (region.casefold(), sku.casefold())
            if key in seen:
                raise forms.ValidationError(f"第 {n} 行同一地区的样品编号重复，请先去重。")
            seen.add(key)
            units.add(unit)
            if len(units) != 1 or unit not in ("件", "卷", "套", "包"):
                raise forms.ValidationError(f"第 {n} 行请统一使用件、卷、套或包中的一种，不换算单位。")
            if amount != "-" and not re.fullmatch("[0-9]{1,9}", amount):
                raise forms.ValidationError(f"第 {n} 行请填实际售出数量（最多九位非负整数），未知填 -。")
            rows.append((region, sku, traits, unit, None if amount == "-" else int(amount)))
        if not rows:
            raise forms.ValidationError("请至少提供一条市场样本。")
        return rows

    def clean(self):
        data = super().clean()
        for key in ("source", "coverage"):
            if key in data and _undisclosed(data[key]):
                self.add_error(key, "请提供可核实的样本依据，不能用未知或占位符代替。")
        if data.get("start") and data.get("end") and not data["start"] <= data["end"] <= timezone.localdate():
            self.add_error("end", "请核对日期顺序，结束日期不得晚于今天。")
        if any(row[-1] is not None for row in data.get("samples", [])) and self.data.getlist("comparable") != ["on"]:
            self.add_error("comparable", "请核对实销依据后勾选，无法确认的销量请填 -。")
        return data

    def comparison(self):
        if self.is_valid():
            return _compare(regions(self.cleaned_data["samples"]))


def regions(rows):
    groups = {}
    for region, sku, traits, unit, qty in rows:
        groups.setdefault(region.casefold(), (region, []))[1].append((sku, traits, qty))
    for region, products in groups.values():
        known = [qty for _, _, qty in products if qty is not None]
        complete = len(known) == len(products)
        leaders = []
        if complete and len(products) >= 2 and max(known) > 0:
            peak = max(known)
            leaders = [sku for sku, _, qty in products if qty == peak]
        dimensions = []
        for index, title in enumerate(DIMENSIONS):
            buckets = defaultdict(list)
            for _, traits, qty in products:
                buckets[traits[index]].append(qty)
            cells = [(name, len(values), sum(values) if complete else None) for name, values in buckets.items()]
            dimensions.append((title, sorted(cells, key=lambda cell: (-(cell[2] if complete else cell[1]), cell[0]))))
        yield dict(name=region, count=len(products), known=len(known), leaders=leaders,
                   peak=max(known) if leaders else None, dimensions=dimensions)


def _percent(ratio):
    # Round half up once, only when formatting. Keep tiny nonzero shares visible.
    points, remainder = divmod(ratio.numerator * 10000, ratio.denominator)
    points += 2 * remainder >= ratio.denominator
    if not points and ratio:
        return "不足 0.01"
    if points == 10000 and ratio < 1:
        return "超过 99.99"
    return f"{points // 100}.{points % 100:02d}"


def _compare(markets):
    local, groups = [], defaultdict(list)
    for region in markets:
        name = region["name"]
        row = dict(name=name, traits=[], total=None)
        local.append(row)
        if region["known"] != region["count"]:
            row["reason"] = "销量不全"
            continue
        total = sum(sold for _, _, sold in region["dimensions"][0][1])
        row["total"] = total
        if not total:
            row["reason"] = "没有正销量"
            continue
        for title, cells in region["dimensions"]:
            missing = [(count, sold) for value, count, sold in cells if _undisclosed(value)]
            trait = dict(title=title)
            row["traits"].append(trait)
            if missing:
                trait.update(missing=sum(n for n, _ in missing), unknown=sum(q for _, q in missing))
                continue
            sales = {label: sold for label, _, sold in cells}
            peak = max(sales.values())
            trait.update(leaders=[label for label, sold in sales.items() if sold == peak],
                         peak=peak, share=_percent(Fraction(peak, total)), single=len(sales) == 1)
            if len(sales) > 1:
                groups[title, tuple(sorted(sales))].append((name, total, sales))

    # Absence of a label does not mean zero sales. Compare identical sets only.
    comparisons = []
    for (title, labels), members in groups.items():
        if len(members) < 2:
            continue
        rows = []
        for label in labels:
            values = []
            for name, total, sales in members:
                ratio = Fraction(sales[label], total)
                values.append(dict(name=name, total=total, sold=sales[label], share=_percent(ratio), ratio=ratio))
            values.sort(key=lambda value: value["ratio"], reverse=True)
            spread = values[0]["ratio"] - values[-1]["ratio"]
            for value in values:
                value["top_tie"] = (spread and value["ratio"] == values[0]["ratio"] == values[1]["ratio"])
            rows.append(dict(label=label, values=values, spread=spread,
                             points=_percent(spread), tiny=0 < spread < Fraction(1, 10000)))
        rows.sort(key=lambda row: row["spread"], reverse=True)
        comparisons.append(dict(title=title, rows=rows))
    return dict(local=local, comparisons=comparisons)
