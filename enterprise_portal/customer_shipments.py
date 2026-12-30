"""Strict tabular adapter for the existing pending procurement review."""
import csv
import hashlib
import re
from io import StringIO

from django import forms

from .customer_procurement import ProcurementForm, UNSUPPORTED, _key


COLUMNS = (
    "kind", "reference", "line", "source", "issued", "plan_year", "buyer", "buyer_tax", "proof",
    "shipper", "consignee", "recipient_role", "supplier", "supplier_proof", "origin",
    "product", "quantity", "unit", "price", "currency",
)
EXCLUDED = re.compile(
    r"货代|货运代理|代收|代理|通知方|仅通知|匿名|汇总|国别统计|中转仓|"
    r"\b(?:freight forward(?:er|ing)|forwarder|notify(?: party)?|agency only|agent|consolidator|"
    r"shipping agent|consignee only|to order|aggregate|anonymous|country totals?)\b", re.I)
MAX_ROWS = 50


class ShipmentImportForm(forms.Form):
    delimiter = forms.ChoiceField(label="列分隔符", choices=[("csv", "CSV · 逗号"), ("tsv", "TSV · 制表符")])
    document_rows = forms.CharField(label="粘贴含表头的明细（最多 50 行，含表头共 100000 字符以内）",
                                    strip=False, max_length=100000, widget=forms.Textarea(attrs={"rows": 7}))
    import_authorized = forms.BooleanField(
        label="有权使用全部企业原件，已逐行核对买方和税号。收货人如有填写，均为该买方本人，非代理、货代或通知方。")

    def __init__(self, profile, *args):
        super().__init__(*args, auto_id="shipments_%s")
        self.profile = profile

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if self.data.get("import_authorized") != "on":
            raise forms.ValidationError("请确认整批授权。")
        text = data["document_rows"].removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        reader = csv.reader(StringIO(text), delimiter="," if data["delimiter"] == "csv" else "\t", strict=True)
        rows, seen = [], set()
        available = 200 - len(self.profile.details.get("procurement", []))
        try:
            if tuple(next(reader, [])) != COLUMNS:
                raise forms.ValidationError("表头或分隔符不符，请复制完整表头并按原顺序填写。")
            for cells in reader:
                n = reader.line_num
                if len(rows) >= MAX_ROWS or len(rows) >= available:
                    raise forms.ValidationError("每批最多 50 行，每档案含撤回历史最多 200 行。整批未保存。")
                if len(cells) != len(COLUMNS) or any(re.search(r"[\x00-\x1f]", cell) for cell in cells):
                    raise forms.ValidationError(f"第 {n} 行列数或换行不符。每条明细限一行。")
                row = dict(zip(COLUMNS, (cell.strip() for cell in cells)))
                role = row.pop("recipient_role")
                if row["kind"] in ("bill", "declaration") and not (row["shipper"] and row["consignee"]):
                    raise forms.ValidationError(f"第 {n} 行缺实际出货人或最终收货人。")
                if role != ("buyer" if row["consignee"] else ""):
                    raise forms.ValidationError(f"第 {n} 行收货身份不符。仅接受已核实的实际买方。")
                # A role word within a company name alone cannot establish a role.
                if (any(EXCLUDED.search(_key(row[k])) or UNSUPPORTED.search(_key(row[k]))
                        for k in ("reference", "source", "proof", "supplier_proof"))
                        or any(EXCLUDED.fullmatch(_key(row[k])) or UNSUPPORTED.search(_key(row[k]))
                               for k in ("buyer", "consignee", "supplier"))):
                    raise forms.ValidationError(f"第 {n} 行含代理、通知方、统计或未证实的信息，请对照原件。")
                if (not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", row["issued"])
                        or not re.fullmatch(r"[0-9]{1,6}", row["line"])
                        or (row["plan_year"] and not re.fullmatch(r"[0-9]{4}", row["plan_year"]))
                        or any(row[k] and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", row[k])
                               for k in ("quantity", "price"))):
                    raise forms.ValidationError(f"第 {n} 行日期、行号或数值格式有误。")
                form = ProcurementForm(self.profile, dict(row, authorized="on"))
                if not form.is_valid():
                    field = next(iter(form.errors))
                    label = form.fields[field].label if field in form.fields else "核对"
                    raise forms.ValidationError(f"第 {n} 行 · {label} · {form.errors[field][0]}")
                key = (row["kind"], _key(row["reference"]), form.cleaned_data["line"])
                if key in seen:
                    raise forms.ValidationError(f"第 {n} 行与本批另一行的单据类型、编号和行号相同。")
                seen.add(key)
                rows.append(form)
        except csv.Error:
            raise forms.ValidationError(f"第 {reader.line_num} 行无法解析，请检查引号与分隔符。")
        if not rows:
            raise forms.ValidationError("请至少填写一条企业明细。")
        self.rows = rows
        self.fingerprint = hashlib.sha256(text.encode("utf-8")).hexdigest()
        return data

    def record(self):
        for n, form in enumerate(self.rows, 2):
            form.record()
            self.profile.details["procurement"][-1].update(
                batch_sha256=self.fingerprint, batch_line=n, batch_format=self.cleaned_data["delimiter"],
                recipient_role="buyer" if form.cleaned_data["consignee"] else "",
            )
