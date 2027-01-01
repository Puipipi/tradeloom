"""Trial-only CNY overhead by order style, before a packing list exists."""
from decimal import Decimal, localcontext

from django import forms

from .trade_forms import count
from .trade_packing import allocate_freight


CATEGORIES = ("rent", "freight", "customs")
BASES = [("", "请选择"), ("pieces", "按成品件数"), ("boxes", "按整箱和尾箱数"), ("cbm", "按预计装箱体积（m³）")]


def amount(label):
    return forms.DecimalField(label=label, min_value=0, max_value=999999999, max_digits=11, decimal_places=2)


class OverheadPreview(forms.Form):
    currency = forms.ChoiceField(label="费用范围", choices=[
        ("", "请选择"), ("CNY", "本单全部款式的整批费用（人民币元）")])
    rent = amount("本批房租水电（元）")
    rent_by = forms.ChoiceField(label="房租水电分摊依据", choices=BASES)
    freight = amount("本批国内运输（元）")
    freight_by = forms.ChoiceField(label="国内运输分摊依据", choices=BASES)
    customs = amount("本批报关等费用（元）")
    customs_by = forms.ChoiceField(label="报关等费用分摊依据", choices=BASES)
    total = forms.DecimalField(label="核对整批费用合计（元）", min_value=0, max_digits=12, decimal_places=2)

    def __init__(self, items, revision, data=None):
        super().__init__(data, prefix="pool")
        self.revision = revision
        self.items = items
        for item, record in sorted(items.items()):
            self.fields[f"cbm_{record.pk}"] = forms.DecimalField(
                label=f"{item} · 单箱体积（m³/箱）", required=False,
                min_value=Decimal(".000000001"), max_digits=18, decimal_places=9)

    def clean(self):
        data = super().clean()
        if self.data.get("revision") != str(self.revision):
            raise forms.ValidationError("本单已更新，请核对款式与数量后重新试算。")
        known = {field.html_name for field in self}
        if any(key.startswith("pool-") and (key not in known or len(self.data.getlist(key)) != 1)
               for key in self.data):
            raise forms.ValidationError("分摊字段重复或款式不符，请刷新后重新填写。")
        size = count("件数")
        try:
            self.sizes = {item: (size.clean(row.details.get("qty")), size.clean(row.details.get("per_box")))
                          for item, row in self.items.items()}
        except forms.ValidationError:
            raise forms.ValidationError("请先核对各款件数与每箱件数，再试算。") from None
        self.by_volume = any(data.get(k + "_by") == "cbm" for k in CATEGORIES)
        for record in self.items.values():
            field = f"cbm_{record.pk}"
            if field not in self.errors and (data.get(field) is not None) != self.by_volume:
                self.add_error(field, "按体积分摊请填齐每款单箱体积。" if self.by_volume else "未按体积分摊，请清空单箱体积。")
        if not self.errors and sum(data[k] for k in CATEGORIES) != data["total"]:
            raise forms.ValidationError("三项费用之和与整批合计不符，请核对金额。")
        return data

    def preview(self):
        data = self.cleaned_data
        rows = []
        for item, record in sorted(self.items.items()):
            qty, per_box = self.sizes[item]
            boxes = (qty + per_box - 1) // per_box
            volume = boxes * data[f"cbm_{record.pk}"] if self.by_volume else None
            rows.append(dict(item=item, qty=qty, pieces=qty, boxes=boxes, cbm=volume))
        quantities = {row["item"]: row["qty"] for row in rows}
        for name in CATEGORIES:
            shares = allocate_freight(rows, quantities, data[name], data[name + "_by"])
            for row, share in zip(rows, shares):
                row[name] = share["amount"]
        for row in rows:
            total = sum(Decimal(row[k]) for k in CATEGORIES)
            row["total"] = f"{total:.2f}"
            row["per_piece"] = f'{total / row["qty"]:.10f}'.rstrip("0").rstrip(".")
        with localcontext() as ctx:
            ctx.prec = 64
            totals = {k: sum(Decimal(row[k]) for row in rows) for k in (*CATEGORIES, "total")}
            if any(totals[k] != data[k] for k in totals):
                self.add_error(None, "各款费用与输入合计不一致，请重新核对。")
                return None
            volume = sum(row["cbm"] for row in rows) if self.by_volume else None
        return dict(rows=rows, qty=sum(quantities.values()), boxes=sum(row["boxes"] for row in rows),
                    cbm=volume, by_volume=self.by_volume, **{k: f"{v:.2f}" for k, v in totals.items()})
