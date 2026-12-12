from django import forms
from django.forms import formset_factory

from workbench.erpnext.service import MAX_PURCHASE_ORDER_ITEMS


class PurchaseOrderDraftForm(forms.Form):
    supplier = forms.CharField(label="供应商", max_length=255)
    company = forms.CharField(label="公司", max_length=255)
    transaction_date = forms.DateField(label="订单日期", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    schedule_date = forms.DateField(label="计划交期", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    currency = forms.RegexField(label="币种", regex=r"[A-Z]{3}", max_length=3, required=False,
                                help_text="填写三个大写英文字母，例如 USD。")
    idempotency_key = forms.CharField(widget=forms.HiddenInput, max_length=200)
    expected_modified = forms.CharField(widget=forms.HiddenInput, max_length=64, required=False)

    def clean(self):
        cleaned = super().clean()
        for field in ("supplier", "company"):
            value = cleaned.get(field)
            if value is not None and value != value.strip():
                self.add_error(field, "请删除首尾空格后重试。")
        return cleaned


class PurchaseOrderItemForm(forms.Form):
    item_code = forms.CharField(label="商品编号", max_length=255, required=False)
    qty = forms.DecimalField(label="数量", max_digits=20, decimal_places=8, required=False, min_value=0)
    rate = forms.DecimalField(label="单价", max_digits=20, decimal_places=8, required=False, min_value=0)
    uom = forms.CharField(label="单位", max_length=140, required=False)
    schedule_date = forms.DateField(label="明细交期", required=False, widget=forms.DateInput(attrs={"type": "date"}))
    warehouse = forms.CharField(label="仓库", max_length=255, required=False)
    DELETE = forms.BooleanField(label="移除此明细", required=False)

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("DELETE") or not self.has_changed():
            return cleaned
        if not cleaned.get("item_code"):
            self.add_error("item_code", "请填写商品编号。")
        if cleaned.get("qty") is None or cleaned.get("qty") <= 0:
            self.add_error("qty", "数量必须大于 0。")
        for field in ("item_code", "uom", "warehouse"):
            value = cleaned.get(field)
            if value and value != value.strip():
                self.add_error(field, "请删除首尾空格后重试。")
        return cleaned


PurchaseOrderItemsFormSet = formset_factory(
    PurchaseOrderItemForm, extra=0, can_delete=True,
    min_num=1, validate_min=True, max_num=MAX_PURCHASE_ORDER_ITEMS, validate_max=True,
    absolute_max=MAX_PURCHASE_ORDER_ITEMS,
)
