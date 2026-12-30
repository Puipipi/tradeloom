"""Compare only the operations included in an outsourcing proposal."""
from decimal import Decimal, localcontext
from fractions import Fraction
import re

from django import forms
from .trade_forms import number, pick, text


def operation(label):
    # A decimal width such as 1.5寸 is part of the process name.
    return re.sub(r"^\d+\s*(?:[)）、]|[.．](?!\d))\s*", "", label.strip()).strip().casefold()


def sheet_scope(rows, measured):
    seen = set(measured)
    for n, row in enumerate(rows, 1):
        for value in row:
            if not isinstance(value, str):
                continue
            for pattern, name in ((r"一胶袋|装袋|入袋", "装袋"), (r"贴条码|贴条形码", "贴条码"),
                                  (r"装箱封箱", "装箱封箱")):
                if name not in seen and re.search(pattern, value):
                    seen.add(name)
                    yield n, name


class MakeBuyForm(forms.Form):
    compare_item = pick("核对款号")
    scope = text("外发包含的工序（按工时测算名称，每行一个）", long=True)
    basis = forms.ChoiceField(label="自产人工依据", choices=[("timed", "按有效工时"), ("actual", "按实际计件价")])
    inside_extra = number("自产每件另付费用（元）")
    outside_price = number("外发每件加工费（元）")
    outside_extra = number("外发每件接送、清残等费用（元）")
    inside_fixed = number("自产才发生的整批费用（元）")
    outside_fixed = number("外发才发生的整批费用（元）")

    def clean_scope(self):
        labels = [v.strip() for v in self.cleaned_data["scope"].splitlines() if v.strip()]
        names = {operation(label): label for label in labels}
        if not names or "" in names or len(names) != len(labels):
            raise forms.ValidationError("请检查工序名，不能留空或重复计入同一道工序。")
        # Each component can carry its own list number. Keep full labels for rate lookup.
        parts = [operation(part) for label in labels for part in re.split(r"[+＋]", label) if part.strip()]
        if len(parts) != len(set(parts)):
            raise forms.ValidationError("组合工序与所选工序有重复，请核对加工范围，避免重复计费。")
        return names


def _rate(row, key):
    # Follow trade_logic's effective hourly output without rounding each division.
    # Rows with just a recorded price retain that price.
    if key == "unit_cost" and all(row.get(k) not in (None, "") for k in ("wage", "seconds", "pieces", "factor")):
        per_hour = 3600 * Fraction(row["pieces"]) / Fraction(row["seconds"])
        return Fraction(row["wage"]) / (per_hour * Fraction(row["factor"]) / 100)
    return Fraction(row[key])


def _decimal(value):
    return Decimal(value.numerator) / value.denominator


def compare(snapshot, data):
    item = data["compare_item"]
    qty = int(snapshot["items"][item].details["qty"])
    key = "actual" if data["basis"] == "actual" else "unit_cost"
    latest = {operation(r.details["process"]): r.details for r in snapshot["groups"]["labor"]
              if r.details["item"] == item}
    scope = data["scope"]
    missing = [label for name, label in scope.items() if latest.get(name, {}).get(key) in (None, "")]
    omitted = [d["process"] for name, d in latest.items() if name not in scope]
    result = dict(missing=missing, omitted=omitted, qty=qty)
    if missing:
        return result
    with localcontext() as ctx:
        ctx.prec = 60
        rates = [(label, _rate(latest[name], key)) for name, label in scope.items()]
        inside = sum(value for _, value in rates) + Fraction(data["inside_extra"])
        outside = Fraction(data["outside_price"] + data["outside_extra"])
        inside_total = inside * qty + Fraction(data["inside_fixed"])
        outside_total = outside * qty + Fraction(data["outside_fixed"])
        difference = inside_total - outside_total
        fixed_gap = Fraction(data["outside_fixed"] - data["inside_fixed"])
        switch = fixed_gap / (inside - outside) if inside != outside else None
        result.update(labor=[(label, _decimal(rate)) for label, rate in rates],
                      inside=_decimal(inside_total / qty), outside=_decimal(outside_total / qty),
                      total_in=_decimal(inside_total), total_out=_decimal(outside_total),
                      switch=_decimal(switch) if switch and switch > 0 else None,
                      lower="外发" if difference > 0 else "自产", difference=_decimal(abs(difference)))
    return result
