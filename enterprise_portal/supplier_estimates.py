"""Owner-entered reverse estimates, isolated from actionable supplier replies."""
import secrets
from decimal import Decimal, localcontext

from django import forms
from django.db import transaction
from django.utils import timezone

from .models import OwnerSupplierEstimate
from .owner_quotes import OwnerQuoteError
from .owner_supplier_quotes import _decimal, _source_origin, freight_scope


class ReverseForm(forms.Form):
    request_key = forms.RegexField(r"\A[a-f0-9]{32}\Z", widget=forms.HiddenInput)
    supplier = forms.CharField(label="拟比价供应商", max_length=120)
    reference = forms.CharField(label="反推编号", max_length=200)
    source = forms.CharField(label="反推依据、目标价及已扣费用", max_length=1500,
                             widget=forms.Textarea(attrs={"rows": 2}))
    source_date = forms.DateField(label="反推日期", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    quantity = forms.ChoiceField(label="适用数量档")
    currency = forms.RegexField(r"\A[A-Z]{3}\Z", label="币种（三位大写代码）", max_length=3)
    unit_price = forms.CharField(label="反推单价", max_length=40)
    tax_basis = forms.ChoiceField(label="税费口径", choices=(
        ("", "请选择"), ("included", "含税"), ("excluded", "未含税")))
    tax_rate = forms.CharField(label="税率（未含税必填，0–1）", max_length=40, required=False)
    freight_basis = forms.ChoiceField(label="运费口径", choices=(
        ("", "请选择"), ("exworks", "出厂，另填到坪山总运费"), ("pingshan", "含运费到坪山")))
    freight = forms.CharField(label="本档另计到坪山总运费（已含填 0）", max_length=40)

    def __init__(self, selected, data=None):
        super().__init__(data, initial={"request_key": secrets.token_hex(16), "source_date": timezone.localdate()},
                         auto_id="reverse_%s")
        self.selected = selected
        req = selected.requirements
        self.fields["quantity"].choices = [(q, f'{q} {req["quote_unit"]}') for q in req["quantities"]]
        self.fields["unit_price"].label += f'（每 {req["quote_unit"]}）'

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if data["source_date"] > timezone.localdate():
            raise forms.ValidationError("反推日期不能晚于今天。")
        data["source_date"] = data["source_date"].isoformat()
        try:
            for field in ("unit_price", "tax_rate", "freight"):
                number = _decimal(data[field], self.fields[field].label, positive=field == "unit_price",
                                  required=field != "tax_rate" or data["tax_basis"] == "excluded")
                if field == "tax_rate" and number is not None and number > 1:
                    raise OwnerQuoteError("税率按 0 至 1 的小数填写。")
                data[field] = "" if number is None else format(number, "f")
            freight_scope(data["freight_basis"], data["freight"])
        except OwnerQuoteError as exc:
            raise forms.ValidationError(str(exc)) from exc
        return data

    @transaction.atomic
    def archive(self, owner):
        selected = self.selected
        if selected.owner_id != owner.pk:
            raise OwnerQuoteError("询价不属于当前账号。", status=403)
        origin = selected.origin
        _source_origin(owner, origin if origin.get("type") == "owner_customer_inquiry_review.v1" else None)
        terms = self.cleaned_data.copy()
        key = terms.pop("request_key")
        terms["unit"] = selected.requirements["quote_unit"]
        record, _ = OwnerSupplierEstimate.objects.get_or_create(
            sourcing=selected, request_key=key, defaults={"terms": terms})
        if record.terms != terms:
            raise OwnerQuoteError("此编号已用于另一条反推记录，请刷新。", status=409)


def reverse_cost(terms):
    """Tax on goods only. Freight is fixed per batch. No fabricated reply inputs."""
    with localcontext() as ctx:
        ctx.prec = 100
        amount = Decimal(terms["quantity"])
        goods = Decimal(terms["unit_price"]) * amount
        if terms["tax_basis"] == "excluded":
            goods *= 1 + Decimal(terms["tax_rate"])
        return (goods + Decimal(terms["freight"])) / amount
