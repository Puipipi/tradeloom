"""A read-only, whole-order cross-check. No amounts are posted or persisted."""
from decimal import Decimal, localcontext

from django import forms

from .trade_forms import number, text


def money(label, required=True):
    return forms.DecimalField(label=label, min_value=0, max_digits=16, decimal_places=2, required=required)


class Actuals(forms.Form):
    credited = money("本单结汇净入账（扣已退客户款和银行内扣后）")
    withheld = money("银行已从结汇款内扣")
    bank_extra = money("银行另付费用（不含内扣）")
    bank_basis = text("本单分摊与结汇、退款及扣费依据")
    materials = money("实际耗用材料成本（已含损耗）")
    loss = money("其中损耗成本（只列示）")
    material_basis = text("领用、退料与损耗依据")
    labor = money("实发人工（含窝工、加班）")
    labor_basis = text("实发工资依据")
    freight = money("货代及其他实际 FOB 费用")
    other = money("其他已核实成本（含税费及分摊）")
    expense_basis = text("货代及其他成本依据")
    budget = money("原同口径成本预算（含银行费）", required=False)
    planned_fx = number("原预算汇率（每订单币种单位折人民币）", "0.000001", required=False)
    budget_basis = forms.CharField(label="原同口径预算或汇率出处", required=False, max_length=180)
    verified = forms.BooleanField(label="已核清本单全部收退款、结汇与成本，分摊无重复，零值也有依据")

    def clean(self):
        d = super().clean()
        if self.data.getlist("verified") != ["on"]:
            raise forms.ValidationError("请核实全部收退款和成本后再复盘。")
        if "loss" in d and "materials" in d and d["loss"] > d["materials"]:
            self.add_error("loss", "损耗不能超过含损耗的材料成本。")
        if (d.get("budget") is not None or d.get("planned_fx")) and not d.get("budget_basis"):
            self.add_error("budget_basis", "请注明原预算或汇率出处。")
        return d


def actuals(order, snapshot, data=None):
    if snapshot.get("payment_issue"):
        return {"actual_block": snapshot["payment_issue"]}
    if not snapshot["contract"] or snapshot["paid"] <= 0 or snapshot["balance"] or snapshot["pending_cash"]:
        return {"actual_block": "请先确认合同，核清本单到账、退款与放单后变动。净收款须为正且与合同相符。"}
    form = Actuals(data, auto_id="actual_%s")
    # Keep exact equality for CNY allocations recorded to fractions of a cent.
    if order.currency == "CNY" and snapshot["paid"] % Decimal("0.01"):
        for key in ("credited", "withheld"):
            form.fields[key] = number(form.fields[key].label + "（按分摊凭据，最多 6 位小数）")
    ctx = {"actual_form": form, "actual_receipts": [
        r for r in snapshot["groups"]["payment"] if r.details["direction"] in ("客户到账", "客户退款")]}
    if not form.is_valid():
        return ctx
    if (data.getlist("revision") != [str(order.revision)] or data.getlist("actual_order") != [str(order.pk)]
            or data.getlist("actual_currency") != [order.currency]):
        form.add_error(None, "订单、版本或币种不符，请刷新后重新核对。")
        return ctx
    if any(len(data.getlist(key)) > 1 for key in form.fields):
        form.add_error(None, "每项仅能填写一次。")
        return ctx
    d = form.cleaned_data
    with localcontext() as context:
        context.prec = 48
        paid = snapshot["paid"]
        gross = d["credited"] + d["withheld"]
        if gross <= 0:
            form.add_error("credited", "请核对扣费前的结汇金额。")
        if order.currency == "CNY":
            if gross != paid:
                form.add_error("credited", "人民币净入账加内扣须与本单扣退款后实收一致。")
            if d["planned_fx"] not in (None, Decimal(1)):
                form.add_error("planned_fx", "人民币汇率只能为 1。")
        if form.errors:
            return ctx
        bank = d["withheld"] + d["bank_extra"]
        cost = d["materials"] + d["labor"] + d["freight"] + d["other"] + bank
        difference = gross - cost
        ctx["actual_difference_places"] = max(2, -difference.normalize().as_tuple().exponent)
        ctx["actual_result"] = dict(
            gross=gross, fx=gross / paid, bank=bank, cost=cost, difference=difference,
            fx_delta=gross - paid * d["planned_fx"] if d["planned_fx"] else None,
            cost_delta=cost - d["budget"] if d["budget"] is not None else None)
    return ctx
