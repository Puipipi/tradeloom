"""Optional owner-side receipt trial. Never write to the order or the ERP ledger."""
from decimal import localcontext

from django import forms

from .trade_cash import ReceiptTrial


class FeeCurrencyTrial(ReceiptTrial):
    """One fixed charge per channel, quoted either in CNY or in the order currency."""

    def __init__(self, data, *, order, balance, owner):
        super().__init__(data, order=order, balance=balance, owner=owner)
        if self.currency == "CNY":
            return
        units = [f"fixed_currency_{key}" for key, _ in self.CHANNELS]
        if self.is_bound and not any(field in self.data for field in units):
            # Legacy forms explicitly labelled both amounts in yuan.
            self.data = self.data.copy()
            for field in units:
                self.data[field] = "CNY"
        order_fields = list(self.fields)
        for key, name in self.CHANNELS:
            amount, field = "fixed_" + key, "fixed_currency_" + key
            self.fields[amount].label = f"{name} · 每笔固定扣费"
            self.fields[field] = forms.ChoiceField(
                label=f"{name} · 固定费币种", initial="CNY",
                choices=[("CNY", "人民币（CNY）"), (self.currency, f"订单币种（{self.currency}）")],
            )
            order_fields.insert(order_fields.index(amount) + 1, field)
        self.order_fields(order_fields)

    def clean(self):
        data = self.cleaned_data
        if hasattr(self.data, "getlist") and any(len(self.data.getlist(k)) > 1 for k in self.fields):
            raise forms.ValidationError("收款试算字段重复，请核对后再比较。")
        if self.currency == "CNY" and any(f"fixed_currency_{k}" in self.data for k, _ in self.CHANNELS):
            raise forms.ValidationError("人民币订单的固定扣费请直接填写人民币金额。")
        if self.errors or self.currency == "CNY":
            return super().clean()

        # Convert the flat fee once at this channel's quote, without rounding it to cents.
        # The native form owns quote validity, percentage fees, final rounding and ranking.
        originals = {}
        try:
            with localcontext() as ctx:
                ctx.prec = 64
                for key, _ in self.CHANNELS:
                    field = "fixed_" + key
                    if data["fixed_currency_" + key] == self.currency and data[field]:
                        originals[field] = data[field]
                        data[field] *= data["rate_" + key]
                        if data[field] > self.fields[field].max_value:
                            self.add_error(field, "固定费折合人民币超出试算范围，请核对金额和币种。")
                super().clean()
        finally:
            for field, amount in originals.items():
                if field in data:  # add_error removes invalid fields
                    data[field] = amount

        if not self.errors and originals and data["target"] is not None:
            # A source-currency fee changes value with the rate. The constant-CNY
            # break-even rate from ReceiptTrial would be misleading here.
            affected = []
            for (key, name), row in zip(self.CHANNELS, self.rows):
                if "fixed_" + key in originals:
                    row.update(floor=None, out_of_range=False)
                    affected.append(name)
            self.result += f"。{'、'.join(affected)}的固定费按{self.currency}扣除，仅核对当前汇率下是否达标。"
        return data
