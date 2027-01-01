"""Authenticated per-order work. Read and write are scoped to the same assignment."""
import json
import re
from itertools import islice
import uuid
from hashlib import sha256
from urllib.parse import urlencode
from django import forms
from django.core import signing
from decimal import localcontext, DecimalException
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction, IntegrityError, OperationalError
from django.db.models import Q, Prefetch, prefetch_related_objects
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from workbench.models import OwnerSku
from .email_login import is_verified_enterprise_session
from .models import TradeOrder, TradeStep, TradeAssignment
from .policy import can_view_business_workflows, trade_member
from . import trade_domains
from .trade_forms import SECTIONS, DUTIES, NewOrder, invoice_form, step_form
from .trade_units import offer_billable
from .trade_logic import validate, state, require, dec, usage_comparison, expense_summary
from .owner_quotes import create_quote, OwnerQuoteError
from .trade_sheets import preview
from .trade_claims import conflicting_claims, receipts, trace_box
from . import erp_context
from . import trade_contacts as contacts
from .trade_buyer import buyer_boundary
from .models import OwnerSupplierReply
from .trade_forms import CartonLimitChange, ContainerCheck, QuotedOrder
from .trade_payables import split_bills
from .trade_payment_check import valid_payment
from .trade_packing import allocate_freight, carton_range_issue, container_check, packing_totals
from . import trade_quote
from .trade_cash import CashPlan, forecast
from .bridge_fx import FeeCurrencyTrial
from .trade_make_buy import MakeBuyForm, compare
from .trade_bom import BillTrial, bill_trial, purchase_draft
from .trade_remnants import available_lots, transfer_lot
from .trade_samples import parcel_form, parcel_key, parcel_report, proof_source, sample_summary
from .trade_channels import ChannelTrial, channel_report
from .trade_dispatch import confirmed_lines, customs_by_style, invoice_data, mark_proofs, packing_workbook
from .trade_labels import barcode_zip
from .trade_transport import BEFORE_SAILING, freight_table, transport_initial, transport_readback
from .trade_price_trial import PriceTrial, PurchaseTaxTrial, batch_trial, checked_cost_basis, trial as price_trial

def cash_context(request,ctx):
    trial=ctx["cash_form"]=CashPlan(request.POST if request.method=="POST" else None)
    if trial.is_valid():
        ctx["cash"]=forecast(request.user,trial.today,**trial.cleaned_data)


PARTS = {
    "operations": ("生产与采购", "lead design sample offer labor cost draft contract material review stock plan report assign"),
    "shipping": ("出货与收款", "quality pack ship payment payable release reconcile"),
    "tasks": ("我的待办", "design material review stock report payment reconcile"),
}
HINT = {
    "sample":"同一款、同一编号重填时以最后一次为准，改版另收费请换新编号。旧版只填本次新增费用。客户承担且达到约定数量时可全额抵扣，不抵扣请留空门槛。",
    "lead":"区分实际采购记录与市场推测。记录联系依据和下次行动，选择拒绝联系后停止本单提醒。",
    "design":"每个款号填一次。收货和排产前可用同一款号更新，改后需要重新核对。条码自动去空格并检查同单重复，13 位数字会核对末位校验码。",
    "offer":"同款可录入多家工厂。数量不足时请取得补价，若确认免加价则填 0。",
    "labor":"每道工序分别计时。同款同工序按最近一次测算计入成本。",
    "cost":"先登记工时。正向测算选择供应商报价。尚未询价可选「反推估价」，按目标售价、毛利和各项费用倒算采购上限。反推结果只供询价。",
    "draft":"请复核数量、币种和成本来源。生成后到「询价与报价」查看和修订，不会自动发给客户。",
    "contract":"记录双方已确认的条件。没有定金填 0。仅在此处登记一次，先核对总额和币种。",
    "material":"不同款请用不同物料批号。另备比例大于 0 时，请按合同确认备品是否收费。收货或排产前同一编号可重新填写。",
    "review":"请逐项对照生产要求、材料和确认样。核对通过后才可收货、领料或排产。",
    "stock":"只登记本单的实际收发。单物料单工序退库时扣除日报已投入量，多物料或多工序按合格件用量核对，低于定额请注明原因。",
    "plan":"先排完每一款的所有工序，再填日报。默认每天生产，可在车间任务单里选择周休、检修和补班日期。",
    "report":"每次只填新增产量，返工后只把复检合格的件数计入进度。耗料与报废用同一单位。若提示耗料差异，请更正数量或说明原因。",
    "assign":"填写已创建的普通账号。对方重新进入工作台后只看到分给自己的工作。收回后不能再提交。",
    "pack":"每款记录一组连续箱号。尾箱未满时请单独称重。先预览，再按客户二次确认的内容保存。修改同一款时需重新确认。",
    "quality":"完工后按款抽检。发现问题先记待返工，返工后覆盖原不合格件再选复检通过。首次检查合格选通过。",
    "ship":"按实际进度依次登记订舱、报关、出运和交提单副本。这里只记录结果，不代办手续。",
    "payment":"仅登记已经核实的本币种流水，一笔一号。支出不冲减应收货款。",
    "payable":"先在生产与采购核对指令。按供应商和采购单合并物料，以双方约定的人民币总额为准。重填同一采购单会更新约定，旧记录仍可查。",
    "release":"交副本后核对尾款。银行实收逐笔核销且合同款已收齐，方可登记放单决定。寄正本或电放仍须人工办理。",
}


def make_draft(order, data, snapshot):
    row = next(r for r in snapshot["groups"]["cost"] if str(r.pk)==data["cost"])
    cost = row.details
    require(cost["source"]=="供应商实报", "反推估价不能生成正式报价草稿，请先核实工厂报价。")
    offer = next((r for r in snapshot["groups"]["offer"] if str(r.pk) == cost.get("offer")), None)
    require(offer is not None, "原供应商报价未找到，请重新核对并测算。")
    require(not offer.exclusion, offer.exclusion)
    checked_cost_basis(cost, offer.details, snapshot["items"].get(cost["item"]), currency=order.currency)
    if offer.details.get("valid_until"):
        require(data["valid"].isoformat() <= offer.details["valid_until"], "供应商回复不能覆盖本次报价有效期。")
    require(not any(r.pk>row.pk and (r.kind in ("design","labor","offer")
                    or (r.kind == "cost" and r.details.get("source") != "反推估价"))
                    and r.details.get("item")==cost["item"] for r in snapshot["rows"]), "款式、询价或工时已更新，请选最新测算。")
    require(not any(r.details["cost"]==data["cost"] for r in snapshot["groups"]["draft"]), "这次测算已经生成过草稿。")
    today, valid = timezone.localdate().isoformat(), data["valid"].isoformat()
    raw = dict(customer_label=order.customer, item_label=(cost["item"]+" · "+snapshot["items"][cost["item"]].details["name"])[:200], quote_unit="件",
               quote_currency=order.currency, basis_currency=order.currency, quote_date=today,
               valid_until=valid, basis_date=timezone.localdate(row.created).isoformat(), basis_valid_until=valid,
               basis_evidence=f'内部测算 {order.number} / {row.pk} · {cost["basis"]}', price_precision="4",
               quantity_1=str(cost["qty"]), cost_1=cost["unit_cost"], margin_1=cost["margin"])
    note, _, _ = _offer_review(offer.details)
    raw["basis_evidence"] += (f' · 供应商报价 #{offer.pk} · {offer.details.get("reference") or "凭据待核对"}'
                              f' · {offer.details["price"]} 元/{offer.details["unit"]} · {note}')
    if cost.get("roll_basis"):
        raw["quote_unit"] = "卷"
        raw["basis_evidence"] += (f' · {cost["roll_trace"]["口径"]} · 20GP 按 24 CBM 报价'
                                  f' · 单柜出口杂费计入 {cost["fob_selected"]} 元')
    draft, _, _ = create_quote(order.owner, raw, uuid.uuid4().hex)
    return dict(cost=data["cost"], valid=valid, draft=str(draft.pk), result="已保存到询价与报价 · "+cost["item"])


def assign(order, data):
    member = get_user_model().objects.filter(username=data["member"]).first()
    args = dict(order=order, member=member, duty=data["duty"])
    if data["method"]=="撤回":
        require(member and TradeAssignment.objects.filter(**args).delete()[0], "没有这项分配，请核对账号。")
    else:
        require(trade_domains.for_owner(order.owner_id).allows(data["duty"]), "该环节未启用，只能撤回已有分工。")
        require(member and trade_member(member), "请填写可用的普通同事账号。")
        require(TradeAssignment.objects.get_or_create(**args)[1], "这项工作已经分配。")
    return dict(data, result=data["method"]+" · "+DUTIES[data["duty"]])


def _offer_review(data):
    """Use the stored batch figures, never the formatted result or a newer tier."""
    fields = SECTIONS["offer"][1]

    def amount(key):
        try:
            return fields[key].clean(data.get(key))
        except ValidationError:
            return None

    unit = data.get("unit")
    if not isinstance(unit, str) or not unit.strip():
        unit = "采购单位待核对"
    need, minimum, extra = amount("need"), amount("moq"), amount("extra")
    notes = [f"原询价 {need:f} {unit}" if need is not None else f"询价量待核对 · {unit}"]
    if amount("price") is None:
        notes.append("供应商单价待核对")
    if need is not None and unit != "采购单位待核对":
        try:
            billed = offer_billable(data)
        except ValidationError:
            notes.append("整包计费依据待核对")
        else:
            pack = amount("billing_pack")
            rule = f"每包 {pack:f} {unit}" if pack else "按询价量试算"
            notes.append(f"{rule} · 计费 {billed:f} {unit}")
    if extra is None:
        if data.get("extra") in (None, "") and minimum is not None and need is not None and need >= minimum:
            notes.append("整批补价及其他费用未另列")
        else:
            notes.append("整批补价及其他费用待核对")
    else:
        waived = extra == 0 and minimum is not None and need is not None and need < minimum
        notes.append(f"整批补价及其他费用 {extra:f} 元" + ("（确认免补价）" if waived else ""))

    basis = data.get("tax")
    known = fields["tax"].valid_value(basis) and basis != "待确认"
    if not known:
        notes.append("税运口径待核对")
    fees = []
    for key, excluded, label in (("charge_tax", "不含税", "另付税费"), ("inbound", "不含运", "到厂运费")):
        value = amount(key)
        required = known and excluded in basis
        if ((value is None and (required or data.get(key) not in (None, "")))
                or (value and known and not required)):
            notes.append(label + "待核对")
        else:
            fees.append(value)
    total = sum(value for value in fees if value is not None) if known and len(fees) == 2 else None
    return " · ".join(notes), extra, total


def _quote_review(snapshot):
    """Annotate only this request's authorized rows. Historical details stay intact."""
    offers = {}
    for row in snapshot["groups"]["offer"]:
        note, extra, total = _offer_review(row.details)
        offers[str(row.pk)] = (row, note, extra)
        row.offer_note = note
        row.review_fees = total
        text = row.details.get("result") or ""
        if extra != 0 or not str(row.details.get("unit") or "").strip():
            text = text.partition("。按实际需求分摊，补价及其他费用为 0 元/")[0]
        row.review_result = f"{text} · {note}"
    for row in snapshot["firm_costs"]:
        offer, note, extra = offers.get(str(row.details.get("offer")), (None, "", None))
        if not offer or offer.pk >= row.pk or offer.details.get("item") != row.details.get("item"):
            note, extra = "原报价关联待核对", None
        text = row.details.get("result") or ""
        if extra != 0:
            text = text.replace("低于起订量，补价及其他费用分摊每件 0 元", "低于起订量，分摊请核对原始整批金额", 1)
        row.review_result = f"{text} · {note}"


def choices_for(s, tab, buyer_user=None, *, reporter=None):
    if buyer_user is not None and tab in ("offer", "cost", "draft"):
        _quote_review(s)
    fields = SECTIONS[tab][1]
    values = {}
    if tab in ("sample", "proof") and buyer_user:
        from .supplier_defects import supplier_options
        values["proof_supplier"] = supplier_options(buyer_user)
    if tab == "plan" and buyer_user:
        from .trade_equipment import machine_choices
        values["machine"] = machine_choices(buyer_user)
    if tab == "lead" and buyer_user and not s["groups"]["contract"]:
        from .trade_channels import buyer_choices
        values["buyer_record"] = buyer_choices(buyer_user)
        if values["buyer_record"] and any(row.details.get("buyer_record") for row in s["groups"]["lead"]):
            values["buyer_record"].insert(0, ("unlink", "取消关联，改按单据上的客户简称统计"))
    if tab == "customs_info":
        values["styles"] = [(k, k+" · "+v.details["name"]) for k, v in s["items"].items()]
    if tab == "claim":
        values["receipt"] = [(key, row[2]) for key, row in receipts(s).items()]
    if tab == "quality":
        values["checked_proof"] = [
            (key, code + " · " + check) for code, row in s["items"].items()
            for key, check in zip(getattr(row, "proof_ids", []), getattr(row, "proof_checks", []))
        ]
    if isinstance(fields.get("item"), forms.ChoiceField):
        values["item"] = [(k, k+" · "+v.details["name"]) for k, v in s["items"].items()]
    if tab in ("payable", "settle"):
        values["purchase_group"] = [(k, f'{v["label"]}（{v["reference"]} 元）') for k, v in s["purchases"].items()]
        values["target_bill"] = [(b["id"], f'{b["label"]} · 待核对 {b["open"]} 元')
                                 for b in s["obligations"].values()] + [("undo", "撤回这笔流水的原关联")]
        values["split_bills"] = split_bills(s["obligations"].values())
        if values["split_bills"]:
            values["target_bill"].insert(-1, ("split", "分到同一供应商的多张采购单"))
        values["transaction_ref"] = [
            (k, f'{d["day"]} · {d["ref"]} · {d["amount"]} · ' + s["links"].get(k, {}).get("label", "未关联"))
            for k, d in s["disbursements"].items()]
    if tab in ("stock", "remnant", "reuse"):
        values["material"] = [(k, k+" · "+v.details["name"]+"（"+v.details["unit"]+"）") for k, v in s["materials"].items()]
    if tab == "report":
        from .trade_report_materials import first_options
        values["first_report"] = list(first_options(s, reporter))
        values["plan"] = [(k, f'{v.details["item"]} · {v.details["process"]} / {v.details["station"]}')
                          for k, v in s["plans"].items()]
    if tab == "cost":
        values["offer"] = []
        for row in reversed(s["groups"]["offer"]):
            if row.exclusion:
                continue
            d = row.details
            unit = d.get("unit") or "采购单位待核对"
            label = f'{d["item"]} · {d["vendor"]} · {d.get("price") or "待核对"} 元 / {unit} · #{row.pk}'
            if hasattr(row, "offer_note"):
                label += " · " + row.offer_note
                if row.review_fees:
                    label += f' · 另列税运 {row.review_fees} 元'
            values["offer"].append((str(row.pk), label))
    if tab == "draft":
        values["cost"] = [(str(r.pk), f'{r.details["item"]} · {getattr(r, "review_result", r.details.get("result", ""))} #{r.pk}')
                          for r in reversed(s["firm_costs"])]
    return values


def check_receipt_allocation(order, data):
    """Serialize payment registration across this owner's orders, including the first allocation."""
    total = data.get("receipt_total")
    if total is not None:
        require(data["direction"] == "客户到账", "整笔金额只适用于客户到账。")
        require(total >= data["amount"], "整笔到账金额不能小于本单金额。")
    else:
        data.pop("receipt_total", None)
    get_user_model().objects.select_for_update(no_key=True).only("pk").get(pk=order.owner_id)
    previous = TradeStep.objects.filter(
        order__owner_id=order.owner_id, kind="payment", details__ref__iexact=data["ref"]
    ).exclude(order=order).values_list("order__customer", "order__currency", "details")
    allocated = data["amount"]
    for customer, currency, entry in previous:
        require(total is not None and valid_payment(entry)
                and entry.get("receipt_total") and entry["direction"] == "客户到账",
                "该流水已登记，请核对凭证编号。只有从首笔就注明整笔金额的客户到账可以分给多单。")
        require(customer == order.customer and currency == order.currency and
                entry["day"] == data["day"].isoformat() and dec(entry["receipt_total"]) == total,
                "这笔到账的客户、币种、日期或整笔金额与首笔不一致。")
        allocated += dec(entry["amount"])
    if total is not None:
        require(allocated <= total, "累计分配不能超过整笔到账金额。")
        data["result"] = f"本次登记后，这笔到账尚余 {total-allocated:f} {order.currency} 未分配。"


class _ReportAccessLost(PermissionDenied):
    """Report authority changed between opening the order and locking it."""


def _is_report_form_navigation(request):
    if (request.method != "POST" or request.GET.getlist("tab") != ["report"]
            or request.content_type != "application/x-www-form-urlencoded" or not request.accepted_types):
        return False
    preferred = request.accepted_types[0]
    return (preferred.main_type, preferred.sub_type) == ("text", "html")


class _PaymentSnapshotChanged(Exception):
    """The page snapshot predates the transaction's locked order revision."""


def save_step(request, order, tab, limited, *, sheet_source=None):
    with transaction.atomic(), localcontext() as ctx:
        ctx.prec = 64
        current = TradeOrder.objects.select_for_update().get(pk=order.pk)
        if limited:
            if not trade_member(request.user) or not current.assignments.filter(member=request.user,duty=tab).exists():
                if tab == "report":
                    raise _ReportAccessLost
                raise PermissionDenied
        elif current.owner_id!=request.user.pk or not can_view_business_workflows(request.user):
            raise PermissionDenied
        if tab in ("release", "bl_collection"):
            from . import trade_bl_release
            trade_bl_release.check_request(request, current, tab, limited)
        if tab in ("release", "payment", "cash_review", "bl_collection") and current.revision != order.revision:
            raise _PaymentSnapshotChanged
        if tab == "report":
            version = str(current.revision)
            if (current.revision != order.revision or request.POST.getlist("revision") != [version]
                    or request.POST.getlist("report_review") not in ([], [version])):
                raise ValidationError("本单已更新，本次未保存。请核对已记录的日报，避免重复报工。", code="report_review")
            if limited:
                require(not request.FILES, "日报不接收附件，本次未保存。请交由负责人在本单的“单据核对”中归档原件，核对数量后再提交日报。")
        else:
            require(str(current.revision)==request.POST.get("revision"),"本单已更新，请刷新后核对最新记录再提交。")
        if tab == "plan" and (
                limited or "machine" in request.GET or
                any(k in request.POST or k in request.GET for k in ("machine_id", "machine_revision", "machine_snapshot")) or
                any(len(request.GET.getlist(k)) > 1 for k in ("order", "tab")) or
                any(len(request.POST.getlist(k)) > 1 for k in ("machine", "station", "process", "machines", "batch_pieces", "daily_cycles", "rate", "day_target", "quota_uplift"))):
            raise PermissionDenied
        if tab == "proof":
            fields = (*SECTIONS["proof"][1], "revision", "action")
            selected = request.POST.getlist("proof_findings")
            if (any(len(request.GET.getlist(k)) > 1 for k in ("order", "tab"))
                    or any(len(request.POST.getlist(k)) > 1 for k in fields if k not in ("proof_findings", "defect_codes"))
                    or len(selected) != len(set(selected))):
                raise ValidationError("产前样信息重复，请重新核对款号、版次及整改项。")
        if tab == "claim" and (
                any(len(request.GET.getlist(key)) > 1 for key in ("order", "tab")) or
                any(len(request.POST.getlist(key)) > 1 for key in SECTIONS["claim"][1])):
            raise PermissionDenied
        if tab == "assign" and "reconcile" in request.POST.getlist("duty"):
            if (len(request.GET.getlist("order")) != 1 or request.GET.getlist("tab") != ["assign"]
                    or any(len(request.POST.getlist(k)) != 1 for k in ("member", "method", "duty", "revision"))):
                raise PermissionDenied
        if tab in ("payment", "payable", "settle", "cash_review"):
            # Reject ambiguity before single-value form widgets silently take the last value.
            fields = (*SECTIONS[tab][1], "receipt_total", "revision", "action")
            if (len(request.GET.getlist("order")) > 1 or len(request.GET.getlist("tab")) > 1 or
                    any(len(request.POST.getlist(key)) > 1 for key in fields) or
                    request.POST.getlist("currency") not in ([], [current.currency])):
                raise PermissionDenied
        s = state(current)
        if tab == "settle":
            options = split_bills(s["obligations"].values())
            if any(k.startswith("share_") and (k not in options or len(values) != 1)
                   for k, values in request.POST.lists()):
                raise PermissionDenied
        if tab == "invoice_info":
            form = invoice_form(s, current.currency, request.POST)
        elif tab == "parcel":
            form = parcel_form(s, request.POST.get("editing"), request.POST)
        else:
            form = step_form(tab, choices_for(s, tab, None if limited else request.user, reporter=request.user if limited else None), request.POST,
                             allow_allocation=not limited)
        if not form.is_valid():
            return form
        if tab == "cost" and request.GET.get("roll") == "1" and not getattr(form, "is_roll", False):
            raise ValidationError("缺少整柜报价依据，请重新进入报价测算。")
        if tab == "cost" and request.GET.get("roll") == "reverse" and not getattr(form, "is_roll_reverse", False):
            raise ValidationError("缺少整卷反推依据，请重新进入按卷反推。")
        if tab == "offer" and len(request.POST.getlist("billing_pack")) > 1:
            form.add_error("billing_pack", "整包计费依据重复，请核对后只填一次。")
            return form
        data = form.cleaned_data
        if tab == "contract":
            if any(len(v) != 1 for _, v in request.POST.lists()):
                raise ValidationError("合同字段重复，请重新核对。")
            if request.POST.getlist("quantity_note"):
                data["quantity_note"] = forms.CharField(max_length=300, required=False).clean(request.POST["quantity_note"])
            if request.POST.getlist("loss_confirm") == ["on"]:
                data["loss_confirm"] = True
        erp_ref = erp_context.bind_write(request, current, tab, limited, s, data)
        if tab in ("proof", "stock"):
            from .supplier_defects import record_findings
            record_findings(request.user, tab, data, s)
        if tab == "proof":
            from .trade_samples import seal_upload
            seal_photo = seal_upload(request, data)
        from .trade_erp import before_save
        production_sheet = before_save(request, s, tab, data)
        if tab == "payment":
            if limited and request.POST.get("receipt_total"):
                raise PermissionDenied
            check_receipt_allocation(current, data)
        if tab == "lead" and data.get("buyer_record"):
            data["buyer_record_label"] = dict(form.fields["buyer_record"].choices)[data["buyer_record"]]
        if tab == "offer" and request.GET.get("reply"):
            seed = contacts.offer_seed(request.user, request.GET["reply"], current.due)
            require(seed, "此供应商回复不适用于本单，请重新询价。")
            reply = OwnerSupplierReply.objects.get(owner=request.user, pk=request.GET["reply"])
            require(all(data[k] == seed[k] for k in ("vendor", "unit", "reference", "moq"))
                    and data["price"] == dec(seed["price"])
                    and (seed["lead"] is None or data["lead"] == seed["lead"]),
                    "带入的供应商、凭据、起订量、交期或价格有变，请先登记新回复。")
            data.update(reply_id=str(reply.pk), reply_digest=reply.payload_digest,
                        valid_until=reply.terms["valid_until"])
        elif tab in ("offer", "material") and ("vendor" in request.GET or "vendor_version" in request.POST):
            if limited:
                raise PermissionDenied
            contacts.bind_supplier(request, data)
        if tab == "bl_collection":
            details = trade_bl_release.collection_details(current, s, data)
        elif tab=="draft":
            details = make_draft(current,data,s)
        elif tab=="assign":
            details = assign(current,data)
        else:
            try:
                details = validate(current,data,tab,s)
                if tab == "release":
                    details.update(trade_bl_release.locked_evidence(current, request.user, s))
                if tab == "plan":
                    from .trade_equipment import record_machine
                    record_machine(current, details)
            except ValidationError as exc:
                if not hasattr(exc, "error_dict"):
                    raise
                form.add_error(None, exc)
                return form
        if tab == "remnant":
            previous = s["remnants"].get((details["material"], details["tag"].casefold()))
            require(request.POST.get("recount","") == (str(previous.pk) if previous else ""),
                    "批号已存在或被更改，请从原记录点「重新盘点」，保留原物料和批号。")
        if tab == "parcel":
            prior = next((row for row in s["parcels"] if parcel_key(row.details) == parcel_key(details)), None)
            require(all(len(request.POST.getlist(k)) <= 1 for k in ("editing", "carrier", "tracking"))
                    and request.POST.get("editing", "") == (str(prior.pk) if prior else ""),
                    "该包裹已存在或编号已变，请从原运单点「更新签收与回访」并保留承运商和编号。")
        if tab == "pack":
            require(request.POST.get("confirmed_marks") == "on", "请预览正唛和侧唛，取得客户二次确认后再登记箱号。")
            details["confirmed_marks"] = True
        if tab == "design" and "term_token" in request.POST:
            from .trade_term_review import review as review_terms
            details["term_review"] = review_terms(request, current, details)
        if erp_ref is not None:
            details["erp_source_step"] = erp_ref
        if sheet_source and not limited and tab in _SHEET_TABS:
            # The saved item is authoritative even when it differs from the suggestion.
            details["sheet_source"] = sheet_source
        row = TradeStep.objects.create(order=current, actor=request.user, kind=tab, details=details)
        if production_sheet is not None:
            from .models import OrderAttachment
            OrderAttachment.objects.create(step=row, content=production_sheet)
        if tab == "proof" and seal_photo is not None:
            from .models import OrderAttachment
            OrderAttachment.objects.create(step=row, content=seal_photo)
        if tab == "plan":
            from .trade_staff import check_plan
            check_plan(current, row, s)
        current.revision += 1
        current.save(update_fields=["revision","updated"])
        if "sheet_source" in details:
            return row  # Bind this receipt to the insert, even if history advances.


@transaction.atomic
def change_carton_limit(request, order, data):
    current = get_object_or_404(TradeOrder.objects.select_for_update(), pk=order.pk, owner=request.user)
    require(str(current.revision) == request.POST.get("revision"), "本单已更新，请刷新后核对最新记录再提交。")
    require(state(current)["shipment"] not in ("已出运", "已交提单副本"), "已经出运，不能更改限重。")
    limit = data["carton_limit"]
    require(current.carton_limit != limit, "本单已使用这个限重。")
    TradeStep.objects.create(order=current, actor=request.user, kind="carton_limit", details={
        "previous":str(current.carton_limit) if current.carton_limit is not None else "",
        "limit":str(limit), "evidence":data["evidence"]})
    current.carton_limit = limit
    current.revision += 1
    current.save(update_fields=["revision", "carton_limit", "updated"])


# One pending receipt per action. Keep the original query flags for panel navigation.
_SAVE_FLAGS = {
    "booking_info_saved", "customs_info_saved", "invoice_info_saved", "remnant_saved",
    "claim_saved", "complaint_saved", "proof_saved", "linked", "transferred",
    "limit_saved", "route_saved", "saved", "export_saved", "erp_recorded",
}


def saved_redirect(request, order, tab, flag, fragment, **extra):
    navigation = erp_context.queue_params(request)
    if flag in ("saved", "erp_recorded") and "erp_ref" in request.GET:
        navigation["erp_ref"] = request.GET["erp_ref"]
    query = urlencode({"order": order.pk, "tab": tab, **navigation, **extra, flag: "1"})
    if flag in _SAVE_FLAGS:
        url = f"{request.path}?{query}&receipt={uuid.uuid4().hex}"
        # Each writer checks the locked order revision and advances it once.
        request.session["trade_save_" + flag] = [
            str(request.user.pk), int(request.POST["revision"]) + 1, url]
    else:
        url = f"{request.path}?{query}"
    return redirect(f"{url}#{fragment}" if fragment else url)


def consume_save(request, order):
    flags = _SAVE_FLAGS.intersection(request.GET)
    if len(flags) != 1:
        return
    flag = flags.pop()
    key = "trade_save_" + flag
    if request.session.get(key) == [str(request.user.pk), order.revision, request.get_full_path()]:
        request.session.pop(key)
        if request.method == "GET":
            return flag


_REPEATABLE = {"design", "offer", "labor", "cost", "material", "pack", "lead", "sample"}


def _mark_previous_customer(groups, tab):
    """A blank lead retains the buyer. A change, including unlink, starts a new scope."""
    if tab not in {"design", "sample", "pack", "lead"}:
        return
    boundary = buyer_boundary(groups, include_first=True)
    if boundary:
        for row in groups[tab]:
            row.before_buyer_change = row.pk < boundary


# Preview values are suggestions. Only the read-only source notes are carried
# through retries. A newer upload replaces this order/tab's issuance.
_SHEET_REVIEWS = "trade_sheet_reviews"
_SHEET_TABS = {"design", "material", "labor", "cost", "pack"}
_FAIR_SUMMARY = "展会成本只核对 F 历史价和 AB 用量。"


def _sheet_key(request, part, order, tab):
    return f"{request.user.pk}:{part}:{order.pk}:{tab}"


def _sheet_digest(values):
    # HTML forms normalize line endings during submission.
    fields = {k: str(v).replace("\r\n", "\n").replace("\r", "\n") for k, v in values.items()}
    return sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def _sheet_notes(first, identifiers, omissions):
    # The instruction parser attaches the whole-sheet omission warning to
    # the first candidate. Keep it apart from that candidate's own remarks.
    if first["context"].startswith("本表未带入："):
        yield first["context"].partition(" · ")[0]
    for line, operation in first.get("scope_gaps", ()):
        yield f"第 {line} 行 · {operation}：本次读到的计时行没有同名工序，请核对是否未测工时、是否另计。"
    # Keep counts and at least the first skipped coordinate ahead of a long
    # identifier list, without dropping the other warnings on the preview.
    yield from omissions[:2]
    yield from first.get("import_warnings", ())
    yield from identifiers
    yield from omissions[2:]
    for key in ("spare_terms", "contract_checks", "packing_notes"):
        yield from first.get(key, ())
    for line, code, name, amount in first.get("process_hints", ()):
        yield f"第 {line} 行 · {code} · {name} +{amount}，未自动加价，请核对计费单位。"


def _sheet_locations(first, omissions):
    # Only parser-generated locations. Never scan the uploader's item, remarks,
    # spare terms or process descriptions for strings that look like cells.
    if first["context"].startswith("本表未带入："):
        # Design and packing expose only generated warnings. Read the leading
        # reference token of each problem and require agreement with its row.
        warning = first["context"].partition("。")[0].removeprefix("本表未带入：")
        for group in warning.split("；"):
            match = re.fullmatch(r"第 ([1-9][0-9]{0,2}) 行（(.+)）", group)
            if not match:
                continue
            line, problems = match.groups()
            for problem in problems.split("、"):
                token, _, label = problem.partition(" ")
                if label and re.fullmatch(rf"(?:[BCDEHIJKLM]{line}|H{line}/I{line})", token):
                    for ref in token.split("/"):
                        yield [ref[0], int(line)]
    for line, _ in first.get("scope_gaps", ()):
        yield ["", line]
    for note in first.get("contract_checks", ()):
        if missing := re.fullmatch(r"数量缺失或格式有误，未计入第 ([1-9][0-9]{0,2}(?:、[1-9][0-9]{0,2})*) 行", note):
            for line in missing[1].split("、"):
                yield ["", int(line)]
    for note in omissions[1:]:
        if skipped := re.fullmatch(r"第 ([1-9][0-9]{0,2}) 行未带入：F\1 历史价[^，]+，AB\1 用量[^。]+。", note):
            for column in ("F", "AB"):
                yield [column, int(skipped[1])]


def _saved_mark_proofs(row, designs):
    """Compare the saved label with the last design at packing time, never a later correction."""
    from .trade_instructions import _packing_warning
    code = row.details.get("item")
    design = next((d for d in reversed(designs) if d.pk < row.pk and d.details.get("item") == code), None)
    proofs = []
    for mark in row.details.get("mark_rows") or ():
        if not isinstance(mark, dict):
            continue
        try:
            review = (design is None or mark.get("item") != code or not isinstance(mark.get("name"), str)
                      or _packing_warning(mark["name"], [design], product_name=True))
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            review = True
        if review:
            mark = dict(mark, name="品名包装待核对 · 请勿印刷 · 原文见款式记录")
        proofs.append(mark)
    return proofs


def _saved_sheet_source(step):
    source = step.details.get("sheet_source")
    if not isinstance(source, dict) or type(source.get("v")) is not int or source["v"] != 1:
        return None
    if (not isinstance(source.get("digest"), str) or not re.fullmatch("[0-9a-f]{64}", source["digest"])
            or type(source.get("row")) is not int or not 1 <= source["row"] <= 512
            or type(source.get("more")) is not bool or not isinstance(source.get("locations"), list)
            or len(source["locations"]) > 8):
        return None
    for position in source["locations"]:
        if (not isinstance(position, list) or len(position) != 2
                or position[0] not in ("", "B", "C", "D", "E", "F", "H", "I", "J", "K", "L", "M", "AB")
                or type(position[1]) is not int or not 1 <= position[1] <= 512):
            return None
    columns = source.get("cached_cost_columns")
    warning = ""
    if (step.kind == "cost" and source["row"] >= 4 and columns in (["F"], ["AB"], ["F", "AB"])
            and all([col, source["row"]] not in source["locations"] for col in columns)):
        cells = "、".join(f'{col}{source["row"]}' for col in columns)
        warning = f"{cells} 为公式上次保存的结果，请重新计算并核对。此提示仅指导入时的原表，保存值可能已修改。"
    return dict(source, cache_warning=warning)


def _sheet_store(request, key, value=None):
    # Only a bounded issue list and issuance metadata, never the workbook
    # or a table of row values. Limit the number of open reviews per session.
    reviews = dict(request.session.get(_SHEET_REVIEWS, {}))
    reviews.pop(key, None)
    if value is not None:
        reviews[key] = value
    request.session[_SHEET_REVIEWS] = dict(list(reviews.items())[-3:])


def _sheet_issue(request, key, order, rows):
    upload = request.FILES["sheet"]
    digest = sha256()
    for chunk in upload.chunks():
        digest.update(chunk)
    record = dict(nonce=uuid.uuid4().hex, revision=order.revision, version=digest.hexdigest()[:12],
                  candidates=len(rows), notes=[])
    checks = rows[0].get("code_checks", ())
    # The parser appends skipped cost rows after the identifier checks.
    split = next((i for i, s in enumerate(checks) if s.startswith(_FAIR_SUMMARY)), len(checks))
    identifiers, omissions = checks[:split], checks[split:]
    if order.owner_id == request.user.pk:
        positions = list(islice(_sheet_locations(rows[0], omissions), 9))
        record["source"] = dict(v=1, digest=digest.hexdigest(), locations=positions[:8], more=len(positions) > 8)
        # Retain only detected column names, keyed by the signed row. No cell values or expressions.
        cached = {str(row["number"]): row["cached_cost_columns"] for row in rows if row.get("cached_cost_columns")}
        if cached:
            record["cached_cost_rows"] = cached
    remaining = 640
    for note in _sheet_notes(rows[0], identifiers, omissions):
        if len(record["notes"]) >= 8 or not remaining:
            record["more"] = True
            break
        record["notes"].append(note[:remaining])
        if len(note) > remaining:
            record["more"] = True
            break
        remaining -= len(note)
    _sheet_store(request, key, record)
    # With no skipped cost rows the parser puts totals in the first row.
    counts = next((s for s in rows[0]["context"].split(" · ") if s.startswith(_FAIR_SUMMARY)), "")
    for row in rows:
        text = row["context"]
        if counts and row is not rows[0]:
            text = counts + " · " + text
        if text.startswith("本表未带入："):
            text = text.partition(" · ")[2]
        if len(text) > 320:
            text = text[:320] + "…请核对原表全文。"
        row["sheet_ticket"] = signing.dumps(
            [row["number"], _sheet_digest(row["values"]), text],
            salt="trade.sheet." + record["nonce"], compress=True,
        )
    return identifiers, omissions


def _sheet_review(request, key, order, tab, action):
    data = request.POST
    record = request.session.get(_SHEET_REVIEWS, {}).get(key)
    token = data.get("sheet_ticket", "")
    if (not record or record["revision"] != order.revision or not token or len(token) > 6144
            or len(data.getlist("sheet_ticket")) != 1 or len(data.getlist("sheet_row")) != 1
            or len(request.GET.getlist("order")) != 1 or len(request.GET.getlist("tab")) > 1
            or request.FILES or action not in (None, "prefill", "preview_marks")
            or (action == "preview_marks" and tab != "pack")):
        return None
    try:
        number, fields, text = signing.loads(token, salt="trade.sheet." + record["nonce"], max_age=1800)
    except signing.BadSignature:
        return None
    if data["sheet_row"] != str(number):
        return None
    if action == "prefill":
        names = SECTIONS[tab][1].keys() & data.keys()
        if any(len(data.getlist(k)) != 1 for k in names) or _sheet_digest({k: data[k] for k in names}) != fields:
            return None
        record["selected"] = number
        if tab == "cost":
            # Only the validated initial field set describes the import. Later manual edits do not.
            record.pop("missing_cost_cell", None)
            if ("old" in names) != ("usage" in names):
                record["missing_cost_cell"] = "AB" if "old" in names else "F"
        _sheet_store(request, key, record)
    elif record.get("selected") != number or data.get("revision") != str(order.revision):
        return None
    source = dict(record["source"], row=number) if record.get("source") else None
    cached = record.get("cached_cost_rows", {}).get(str(number))
    if source and tab == "cost" and action is None and cached in (["F"], ["AB"], ["F", "AB"]):
        source["cached_cost_columns"] = cached
    gap = record.get("missing_cost_cell")
    if source and tab == "cost" and action is None and gap in ("F", "AB"):
        locations = [[gap, number], *source["locations"]]
        source.update(locations=locations[:8], more=source["more"] or len(locations) > 8)
    return dict(number=number, ticket=token, context=text, version=record["version"], source=source,
                notes=record["notes"], more=record.get("more"), candidates=record["candidates"])


def _accounting_drafts(request, order, ctx, snapshot, action):
    """Explicit session drafts only. Never restore a human decision or write a TradeStep."""
    operations = {"keep_payment": "payment", "keep_cash_review": "cash_review"}
    save = operations.get(action)
    resume = request.GET.get("resume_draft") if request.method == "GET" else None
    if ctx["limited"] or ctx["part"] != "shipping" or order.owner_id != request.user.pk:
        if save or resume is not None:
            raise PermissionDenied
        return
    kinds = ["payment"]
    if snapshot["released"] and snapshot["pending_cash"]:
        kinds.append("cash_review")
    if save or resume is not None:
        if (request.GET.getlist("order") != [str(order.pk)] or request.GET.getlist("tab") != ["payment"]
                or (resume is not None and request.GET.getlist("resume_draft") != [resume])):
            raise PermissionDenied
        if save and save not in kinds:
            raise PermissionDenied

    def conflict():
        return render(request, "enterprise_portal/trade.html", {
            "title": ctx["title"], "payment_retry_order_id": order.pk, "tab": "payment", "draft_conflict": True,
        }, status=409)

    if resume is not None and resume not in kinds:
        return conflict()
    for kind in kinds:
        key = f"accounting_draft:{request.user.pk}:{order.pk}:{kind}"
        draft = request.session.get(key, {})
        version = draft.get("version", 0)
        submitted = request.method == "POST" and action == (None if kind == "payment" else kind)
        if submitted and ("draft_version" in request.POST or "draft_order" in request.POST):
            if request.POST.getlist("draft_order") != [str(order.pk)]:
                raise PermissionDenied
            if request.POST.getlist("draft_version") != [str(version)]:
                return conflict()
        ctx[kind + "_draft_version"] = version
        if draft and draft["revision"] == order.revision and draft["currency"] == order.currency:
            ctx[kind + "_draft_available"] = True
            # Only compare a failed edit with the exact draft reopened in this form.
            # A normal entry page can have an unrelated draft at the same revision.
            if (submitted and request.GET.getlist("resume_draft") == [kind]
                    and request.GET.getlist("draft_version") == [str(version)]
                    and request.POST.getlist("draft_version") == [str(version)]
                    and request.POST.getlist("revision") == [str(order.revision)]):
                ctx["previous_" + kind + "_draft"] = draft["values"]
        if resume == kind:
            if not ctx.get(kind + "_draft_available") or request.GET.getlist("draft_version") != [str(version)]:
                return conflict()
            ctx["resume_" + kind] = draft["values"]
        if save != kind:
            continue
        fields = set(SECTIONS[kind][1])
        if kind == "payment":
            fields.add("receipt_total")
        allowed = fields | {"action", "revision", "draft_order", "draft_version", "csrfmiddlewaretoken"}
        post = request.POST
        if (request.FILES or set(post) - allowed or post.get("draft_order") != str(order.pk)
                or any(len(post.getlist(k)) != 1 for k in post)):
            raise PermissionDenied
        if post.get("revision") != str(order.revision) or post.get("draft_version") != str(version):
            return conflict()
        values = {k: post[k] for k in fields - {"confirmed"} if k in post}
        if any(len(value) > 1200 for value in values.values()):
            return HttpResponseBadRequest("草稿字段过长，请精简后再暂存。")
        request.session[key] = {"revision": order.revision, "currency": order.currency,
                                "version": version + 1, "values": values}
        return redirect(f"{request.path}?order={order.pk}&tab=payment#" + ("step-form" if kind == "payment" else kind))


def order_context(request, order, tab, limited, ctx, s, action):
    if tab == "payment":
        draft_response = _accounting_drafts(request, order, ctx, s, action)
        if draft_response is not None:
            return draft_response
    sheet_key = _sheet_key(request, ctx["part"], order, tab)
    ctx["trade_saved"] = consume_save(request, order)
    picks = choices_for(s, tab, None if limited else request.user, reporter=request.user if limited else None)
    if action in ("share_sample_image", "withdraw_sample_image"):
        if limited or tab != "plan" or ctx["part"] != "operations":
            raise PermissionDenied
        from .trade_workshop_images import change_image
        try:
            return change_image(request, order, action == "withdraw_sample_image")
        except ValidationError as exc:
            ctx["warning"] = " ".join(exc.messages)
            ctx["form"] = step_form(tab, picks)
            return
    ranking = action == "compare_suppliers"
    if ranking and (limited or tab != "offer" or not s["groups"]["offer"]):
        raise PermissionDenied
    if action == "read_report":
        if tab != "report":
            raise PermissionDenied
        from .trade_report_text import preview_lines, preview_text
        data = request.POST
        if (len(data.getlist("entry_text")) > 1 or data.getlist("entry_mode") not in ([], ["lines"])
                or ("entry_line" in data and ("entry_mode" in data or len(data.getlist("entry_line")) != 1))):
            return HttpResponseBadRequest("请重新选择一条报工记录。")
        text = data.get("entry_text", "")
        ctx["entry_text"] = text[:1200]
        initial = {"day": ""}
        if not text.strip() or len(text) > 1200:
            ctx["entry_notes"] = ["请填写 1200 字以内的报工记录。"]
        elif data.get("revision") != str(order.revision):
            ctx["entry_notes"] = ["本单有更新，请核对后重新读取。"]
        elif "entry_mode" in data or "entry_line" in data:
            rows, notes = preview_lines(text, s, timezone.localdate())
            ctx.update(entry_rows=rows, entry_notes=notes)
            for row in rows:
                if not row["notes"]:
                    check = step_form(tab, picks, row["fields"])
                    for field, errors in check.errors.items():
                        row["notes"].append(f"{check.fields[field].label}：{errors[0]}")
                # Recheck the exact displayed line, even if the editor changed after preview.
                if data.get("entry_line") == f'{row["number"]}:{row["source"]}' and not row["notes"]:
                    initial = row["fields"]
                    ctx["selected_entry"] = row["number"]
            if "entry_line" in data and not ctx.get("selected_entry"):
                notes.append("该行尚不能带入，请修正原文后重新预览。")
        else:
            initial, ctx["entry_notes"] = preview_text(text, s, timezone.localdate())
        ctx["form"] = step_form(tab, picks, initial=initial)
        return
    if action == "lot_link":
        if tab != "pack" or limited:
            raise PermissionDenied
        try:
            ctx["trace"] = trace_box(s, request.POST.get("box", ""))
            invalid = save_step(request, order, "lot_link", limited)
        except ValidationError as exc:
            ctx["warning"] = " ".join(exc.messages)
        else:
            if invalid is None:
                return saved_redirect(request, order, tab, "linked", "trace", box=ctx["trace"]["box"])
            ctx["warning"] = "请核对箱号并填写领料及装箱凭据或撤回原因。"
        ctx["form"] = step_form(tab, picks)
        return
    if tab == "pack" and not limited and "box" in request.GET:
        try:
            if len(request.GET.getlist("box")) != 1:
                ctx["ambiguous_box"] = True
                raise ValidationError("请一次只核对一个箱号。")
            ctx["trace"] = trace_box(s, request.GET["box"])
        except ValidationError as exc:
            ctx["trace_warning"] = " ".join(exc.messages)
    initial = {k:v[0][0] for k,v in picks.items()
               if k != "first_report" and len(v)==1 and isinstance(SECTIONS[tab][1].get(k), forms.ChoiceField)}
    if action == "instruction_book":
        if tab != "review" or limited:
            raise PermissionDenied
        from .trade_instructions import instruction_book, instruction_swatches
        if request.POST.get("revision") != str(order.revision) or not s["items"]:
            ctx["warning"] = "请先登记款式，并刷新后按最新版本导出。"
            ctx["form"] = step_form(tab, picks)
            return
        try:
            swatches = instruction_swatches(s["items"], request.FILES) if request.FILES else {}
        except ValidationError as exc:
            ctx["warning"] = " ".join(exc.messages)
            ctx["form"] = step_form(tab, picks)
            return
        return instruction_book(order, s, swatches)
    if action in ("packing_book", "barcode_zip", "invoice_book"):
        if limited or tab != "pack":
            raise PermissionDenied
        try:
            lines = confirmed_lines(order, s, request.POST.get("revision"))
            if action == "barcode_zip":
                return barcode_zip(order, lines)
            if action == "invoice_book":
                return packing_workbook(order, s, lines, invoice=invoice_data(s))
        except ValidationError as exc:
            ctx["warning"] = " ".join(exc.messages)
            ctx["form"] = step_form(tab, picks, initial=initial)
            return
        return packing_workbook(order, s, lines)
    if tab=="cost":
        if order.currency=="CNY":
            initial["exchange"]=1
    if not limited:
        source = ctx["source"] = trade_quote.linked_source(order)
        if source and not (tab == "material" and s["critical"]):
            initial.update(trade_quote.defaults(source, tab, s))
        if tab=="offer":
            if ranking or request.GET.get("performance") == "1":
                from .trade_scorecard import performance, MatchForm, automatic, compare as compare_suppliers
                offers = s["groups"]["offer"]
                stats = ctx["vendor_stats"] = performance(order, (r.details["vendor"] for r in offers))
                ctx["match_form"] = MatchForm(offers, request.POST if ranking else None)
                if request.method == "GET" and offers:
                    ctx["ranked"], ctx["match_note"] = automatic(s, stats, request.user)
                    if ctx["ranked"]:
                        ctx["automatic_match"] = True
                        ctx["match_form"].initial.update(basis=ctx["ranked"]["basis"],
                                                         preference=ctx["ranked"]["preference"])
            ctx["recent_replies"]=OwnerSupplierReply.objects.filter(owner=request.user,sourcing__owner=request.user).order_by("-created_at")[:12]
            for reply in ctx["recent_replies"]:
                reply.exclusion = contacts.offer_import_block(reply.terms, order.due)
            if request.GET.get("reply"):
                seed=contacts.offer_seed(request.user,request.GET["reply"],order.due)
                if seed:
                    ctx["seeded"]=True
                    initial.update(seed)
                else:
                    ctx["warning"]="只可带入有效的人民币报价，请核对币种、单位、样品和交期。"
        if tab in ("offer","material","plan","report"):
            key,kind,field=("vendor","suppliers","vendor") if tab in ("offer","material") else ("staff","staff","operator")
            ctx["suggestions"]=contacts.picks(request.user,kind)
            ctx["suggest_field"]=field
            if request.GET.get(key):
                selected=contacts.card_for(request.user,kind,request.GET[key])
                if tab == "offer" and request.GET.get("reply"):
                    # POST requires the original reply's supplier. Never relabel its price.
                    warning = "已指定供应商回复，未带入名录资料。请分开选择。"
                    if not contacts.selectable(selected):
                        warning += contacts.selection_warning(selected)
                    ctx["warning"] = ctx.get("warning", "") + warning
                elif contacts.selectable(selected):
                    if kind == "suppliers":
                        if tab == "material":
                            # A different factory must never inherit linked quote terms.
                            initial = {}
                        group = contacts.supplier_group(request, selected)
                        if group and tab == "offer":
                            initial["position"] = "固定" if group.primary else "备选"
                        ctx.update(vendor_card=selected, vendor_group=group,
                                   vendor_version=(selected.version if request.method == "GET" else
                                                   request.POST.get("vendor_version", "")),
                                   vendor_dates=contacts.credential_dates(selected))
                    initial[field]=selected.label
                else:
                    ctx["warning"] = contacts.selection_warning(selected)
        if tab=="material" and not request.GET.get("vendor") and len(s["items"])==1 and len(s["firm_costs"])==1 and not s["materials"]:
            last=s["firm_costs"][0].details
            chosen=next((r.details for r in s["groups"]["offer"] if str(r.pk)==last.get("offer") and not r.exclusion),None)
            if chosen and chosen.get("billing_pack"):
                ctx["warning"] = "原报价按整包计费，请分别核对实际用量与采购计费量后手填物料。"
            elif chosen and last["item"] not in s["unchecked"]:
                try:
                    checked_cost_basis(last, chosen, s["items"].get(last["item"]), currency=order.currency)
                except ValidationError as exc:
                    ctx["warning"] = " ".join(filter(None, (ctx.get("warning"), *exc.messages)))
                else:
                    initial.update(item=last["item"],vendor=chosen["vendor"],unit=chosen["unit"],unit_price=chosen["price"],
                                   usage=last["usage"],tax=chosen["tax"])
                    ctx["material_seed"]=True
        if ctx.get("handoff_item"):
            initial["item"] = ctx["handoff_item"]
        if tab=="ship":
            stages=["已订舱","已报关","已出运","已交提单副本"]
            if len(s["groups"]["ship"])<4:
                initial["stage"]=stages[len(s["groups"]["ship"])]
    if tab in _REPEATABLE and "copy" in request.GET:
        source = next((r for r in s["groups"][tab] if str(r.pk)==request.GET.get("copy")),None)
        if source and (not limited or source.actor_id==request.user.pk):
            if getattr(source, "before_buyer_change", False):
                ctx["warning"] = "客户关联已变更，未带入旧记录。请按当前客户的要求重新填写。"
            else:
                initial = dict(source.details)
                initial.pop("sheet_source", None)
                # Leaving the buyer choice blank retains the current association.
                if tab == "lead":
                    initial.pop("buyer_record", None)
    route_post = action == "save_route"
    if route_post and (limited or tab != "plan"):
        raise PermissionDenied
    if not limited and tab in ("plan", "labor"):
        from .trade_routes import SaveRoute, save_route, select_route
        select_route(request.user, request.GET, tab, initial, ctx)
        if tab == "plan" and (route_post or s["plans"]):
            route = ctx["route_form"] = SaveRoute(s, request.POST if route_post else None)
            if route_post:
                if route.is_valid():
                    try:
                        route_id = save_route(request.user, order, request.POST.get("revision"), route.cleaned_data)
                    except ValidationError as exc:
                        route.add_error(None, exc)
                    else:
                        return saved_redirect(request, order, tab, "route_saved", "routes", route=route_id)
                ctx["form"] = step_form(tab, picks, initial=initial)
                return
    print_post = action in {"print_register", "print_lookup", "print_withdraw"}
    if (print_post or "print_scope" in request.POST) and (limited or tab != "design" or not print_post):
        raise PermissionDenied
    if tab=="design" and not limited:
        from .trade_recall import previous_packing
        from .trade_artwork import panel
        if request.method == "GET" or print_post:
            response = panel(request, order, s, ctx, action)
            if print_post:
                ctx["form"] = step_form(tab, picks)
                return response
        ctx["previous_packing"] = previous_packing(request.user, order)
        catalog = OwnerSku.objects.filter(owner=request.user,active=True)
        ctx["catalog"] = catalog.order_by("sku")[:500]
        sku = catalog.filter(pk=request.GET.get("sku","")).first()
        if sku:
            initial = {"item":sku.sku, "name":sku.name, "width":sku.size+" "+sku.material}
    checking_bill = action in ("bill_trial", "bill_book")
    if checking_bill and (limited or tab != "material"):
        raise PermissionDenied
    if tab == "material" and not limited:
        ctx["bill_form"] = BillTrial(request.POST if checking_bill else None, s)
    changing_limit = not limited and tab == "pack" and action == "carton_limit"
    checking_load = not limited and tab == "pack" and action == "check_load"
    if tab == "pack" and not limited:
        ctx["limit_form"] = CartonLimitChange(request.POST if changing_limit else None)
        ctx["limit_history"] = list(reversed(s["groups"]["carton_limit"]))
        ctx["container_form"] = ContainerCheck(request.POST if checking_load else None)
        # The order and its packing steps are read separately. Recheck after both reads.
        load_current = action not in ("compare_loads", "check_load") or TradeOrder.objects.filter(
            pk=order.pk, owner=request.user, revision=order.revision).exists()
        ctx["unpacked"] = len(s["items"].keys() - s["packs"].keys())
        if s["packs"]:
            from .trade_load_options import load_options
            values = request.POST if action == "compare_loads" else None
            ctx["load_options"] = load_options(s, order.revision, values, current=load_current)
    matching = tab == "payable" and not limited and action == "settle"
    comparing = tab == "labor" and not limited and action == "make_buy"
    repricing = action in ("price_trial", "price_lookup")
    tax_trial = action == "purchase_tax"
    if (repricing or tax_trial) and (tab != "cost" or limited):
        raise PermissionDenied
    if tab == "cost" and not limited:
        trial = ctx["price_trial_form"] = PriceTrial(
            request.POST if repricing else None, orders=TradeOrder.objects.filter(owner=request.user), current=order)
        ctx["purchase_tax_form"] = PurchaseTaxTrial(request.POST if tax_trial else None)
        if len(s["items"]) > 1:
            from .trade_overhead import OverheadPreview
            data = request.POST if action == "split_overhead" else None
            ctx["overhead_form"] = OverheadPreview(s["items"], order.revision, data)
    if tab == "labor" and not limited:
        check = ctx["make_buy_form"] = MakeBuyForm(request.POST if comparing else None)
        check.fields["compare_item"].choices = picks["item"]
    if tab == "payable" and not limited:
        ctx["settlement_form"] = step_form("settle", picks, request.POST if matching else None)
    collection_post = action == "bl_collection"
    if collection_post and (limited or tab != "release"):
        raise PermissionDenied
    if tab == "release" and not limited:
        from .trade_bl_release import collection_for
        if collection_post or (s["copy_record"] and not s["released"] and not collection_for(s)
                               and s["balance"] is not None and s["balance"] > 0):
            latest = s["groups"]["ship"][-1].pk if s["copy_record"] else None
            ctx["bl_collection_form"] = step_form("bl_collection", {}, request.POST if collection_post else None,
                                                   initial={"copy_id": latest})
    cash_post = action == "cash_review"
    if cash_post and (tab != "payment" or limited or not s["released"]):
        raise PermissionDenied
    if not limited and tab == "payment" and s["released"] and (s["pending_cash"] or cash_post):
        ctx["cash_review_form"] = step_form("cash_review", {}, request.POST if cash_post else None,
                                            initial=ctx.get("resume_cash_review"))
    bank_post = action == "bank_review"
    show_review = tab in ("contract", "payment", "release") and not limited
    lookup_post = action == "name_check"
    if (bank_post or lookup_post) and (not show_review or s["released"]):
        raise PermissionDenied
    if show_review:
        ctx["show_review"] = True
        if not s["released"]:
            from .trade_payment_review import PARTIES
            # Reuse the shipping-document boundary for defaults, never for the order's hold history.
            reviews = s["groups"]["bank_review"]
            prior_buyer = bool(reviews and reviews[-1].pk < buyer_boundary(s["groups"]))
            ctx["review_before_buyer_change"] = prior_buyer
            previous_review = {} if prior_buyer else s["bank_review"]["latest"]
            seed = {k: previous_review[k] for k in PARTIES if k in previous_review}
            ctx["bank_review_form"] = step_form("bank_review", {}, request.POST if bank_post else None, initial=seed)
            from .trade_name_check import NameCheck
            ctx["name_form"] = NameCheck(request.POST if lookup_post else None,
                request.FILES if lookup_post else None, initial=seed, auto_id="id_screen_%s")
    precheck_post = action == "precheck"
    if precheck_post and (tab != "contract" or limited):
        raise PermissionDenied
    if tab == "contract" and not limited:
        from .trade_preflight import review
        precheck = ctx["precheck"] = review(s)
        if s["shipment"] not in ("已出运", "已交提单副本"):
            ctx["precheck_form"] = step_form("precheck", {}, request.POST if precheck_post else None,
                                              initial=precheck["seed"])
        elif precheck_post:
            raise PermissionDenied
    proposing = action == "sample_proposal"
    trial_post = action == "trial"
    if (trial_post or proposing) and (tab != "design" or limited or not s["items"]):
        raise PermissionDenied
    if tab=="design" and not limited and s["items"]:
        from .trade_trial import sample_proposal, trial_rows
        ctx["trial_form"] = step_form("trial",choices_for(s,"trial"),request.POST if trial_post else None)
        ctx["trial_results"] = list(trial_rows(s))
        ctx["can_propose"] = "copy" not in request.GET and not any(s["groups"][k] for k in ("stock", "plan", "pack"))
        if proposing and not ctx["can_propose"]:
            raise PermissionDenied
        if ctx["can_propose"] and (proposing or (request.method == "GET" and "idea_q" in request.GET)):
            sample_proposal(request, order, s["items"], ctx)
    proof_post = action == "proof"
    if proof_post and (tab != "sample" or limited):
        raise PermissionDenied
    if tab == "sample" and s["items"] and not limited:
        ctx["proof_form"] = step_form("proof", picks, request.POST if proof_post else None)
    if proof_post and not s["items"]:
        raise ValidationError("请先录入款式。")
    parcel_post = action == "parcel"
    if parcel_post and (tab != "sample" or limited):
        raise PermissionDenied
    if tab == "sample":
        editing = request.POST.get("editing") if parcel_post else request.GET.get("parcel")
        ctx["editing"] = editing or ""
        ctx["parcel_form"] = parcel_form(s, editing, request.POST if parcel_post else None)
    transit_post = action == "transit"
    if transit_post and (tab != "ship" or limited or not s["groups"]["ship"]):
        raise PermissionDenied
    if tab == "ship" and s["groups"]["ship"]:
        ctx["shipping_days"], ctx["transport_history"] = transport_readback(s)
        defaults = s["transit"] or {"expected": s["transport"].get("arrival_port")}
        ctx["transit_form"] = step_form("transit", {}, request.POST if transit_post else None, initial=defaults)
    export_post = action == "export_record"
    if export_post and (limited or tab != "ship" or ctx["part"] != "shipping"):
        raise PermissionDenied
    if tab == "ship" and not limited:
        from . import trade_export
        trade_export.panel(order, s, ctx)
        filters = _order_list_filters(request.GET.get("list_q"), request.GET.get("list_page"), None)
        export_return = {"list_" + k: v for k, v in filters.items()}
        if request.GET.getlist("erp_return") == ["1"]:
            export_return["erp_return"] = "1"
        ctx["export_suffix"] = "&" + urlencode(export_return) if export_return else ""
    freight_post = action == "freight"
    if freight_post and (tab != "ship" or limited or s["shipment"] in ("已出运", "已交提单副本")):
        raise PermissionDenied
    if tab == "ship":
        offers = s["groups"]["freight"]
        ctx["freight_table"] = freight_table(offers, timezone.localdate())
        if s["shipment"] not in ("已出运", "已交提单副本"):
            base = next((r.details for r in offers if str(r.pk) == request.GET.get("freight")), {})
            ctx["freight_form"] = step_form("freight", {}, request.POST if freight_post else None, initial=base)
    transport_post = action == "transport"
    if transport_post and (tab != "ship" or limited or s["shipment"] not in BEFORE_SAILING):
        raise PermissionDenied
    if tab == "ship" and s["shipment"] in BEFORE_SAILING:
        schedule = transport_initial(s["transport"])
        if s["transit"]:
            schedule["arrival_port"] = s["transit"]["expected"]
        ctx["transport_form"] = step_form("transport", {}, request.POST if transport_post else None, initial=schedule)
    comparing_net = action == "compare_net"
    if comparing_net and (tab != "payment" or limited):
        raise PermissionDenied
    if tab == "payment" and not limited:
        bank = ctx["bank_form"] = FeeCurrencyTrial(request.POST if comparing_net else None,
                                                  order=order, balance=s["balance"], owner=request.user)
    customs_post = action == "customs_info"
    if customs_post and (tab != "pack" or limited):
        raise PermissionDenied
    if tab == "pack" and not limited and s["items"]:
        by_style = customs_by_style(s)
        ctx["customs_missing"] = len(s["items"]) - len(by_style)
        if customs_post or request.GET.get("customs") or request.GET.get("customs_info_saved"):
            ctx["customs_table"] = [(code, by_style.get(code)) for code in s["items"]]
            style = request.GET.get("style")
            selected = dict(by_style[style], styles=[style]) if style in by_style else {}
            ctx["customs_info_form"] = step_form("customs_info", choices_for(s, "customs_info"),
                                                request.POST if customs_post else None, initial=selected)
    invoice_post = action == "invoice_info"
    if invoice_post and (tab != "pack" or limited):
        raise PermissionDenied
    if tab == "pack" and not limited and (invoice_post or request.GET.get("invoice")):
        ctx["invoice_info_form"] = invoice_form(s, order.currency, request.POST if invoice_post else None)
    booking_post = action == "booking_info"
    if booking_post and (tab != "pack" or limited):
        raise PermissionDenied
    if tab == "pack" and not limited:
        existing = s["groups"]["booking_info"]
        ctx["booking_info_form"] = step_form("booking_info", {}, request.POST if booking_post else None,
                                             initial=existing[-1].details if existing else {})
        if request.method == "GET" and (not existing or
                ("invoice_info_form" in ctx and not s["groups"]["invoice_info"])):
            from .company_profile import address
            sender = address(request.user)
            if sender and not existing:
                ctx["booking_info_form"].initial["shipper"] = sender
                ctx["shipper_prefilled"] = True
            if sender and "invoice_info_form" in ctx and not s["groups"]["invoice_info"]:
                ctx["invoice_info_form"].initial["seller"] = sender
                ctx["seller_prefilled"] = True
    reusing = action == "reuse"
    if reusing and (tab != "stock" or limited):
        raise PermissionDenied
    if tab == "stock" and not limited and (reusing or request.GET.get("reuse")):
        options = choices_for(s, "reuse")
        options["source_lot"] = available_lots(request.user, order)
        ctx["reuse_form"] = step_form("reuse", options, request.POST if reusing else None)
        ctx["reuse_form"].fields["source_lot"].error_messages["invalid_choice"] = "余料有变，请重新核对批号和数量。"
    remnant_post = action == "remnant"
    if remnant_post and (tab != "stock" or limited):
        raise PermissionDenied
    if tab == "stock" and not limited:
        editing = request.POST.get("recount") if remnant_post else request.GET.get("lot_edit")
        ctx["recount"] = editing or ""
        old = next((r.details for r in s["remnants"].values() if str(r.pk) == editing), {})
        ctx["remnant_edit_missing"] = bool(editing and not old)
        ctx["remnant_form"] = step_form("remnant", choices_for(s, "remnant"),
                                        request.POST if remnant_post else None, initial=old)
    claim_post = action == "claim"
    if claim_post and (limited or tab != "stock"):
        raise PermissionDenied
    if tab == "stock" and not limited:
        choices = choices_for(s, "claim")
        refs = request.GET.getlist("claim")
        selected = refs[0] if len(refs) == 1 and refs[0] in dict(choices["receipt"]) else ""
        ctx["claim_warning"] = bool(refs and not selected and not claim_post)
        ctx["claim_conflicts"] = conflicting_claims(s)
        prior = s["claims"].get(selected)
        defaults = dict(prior.details, prior=str(prior.pk), change_note="") if prior else {"receipt":selected}
        ctx["claim_form"] = step_form("claim", choices, request.POST if claim_post else None, initial=defaults)
    complaint_post = action == "complaint"
    if complaint_post and (limited or tab != "pack"):
        raise PermissionDenied
    if tab == "pack" and not limited and (complaint_post or s["shipment"] in ("已出运", "已交提单副本")):
        ctx["complaint_rows"] = s["complaints"].values()
        ids = request.GET.getlist("case")
        case = next((r for r in ctx["complaint_rows"] if ids == [str(r.pk)]), None)
        ctx["case_warning"] = bool(ids and not case and not complaint_post)
        defaults = {"box":ctx["trace"]["box"]} if ctx.get("trace") else {}
        if case:
            defaults = dict(case.details, prior=str(case.pk), change="")
        ctx["complaint_form"] = step_form("complaint", {}, request.POST if complaint_post else None, initial=defaults)
    if any((cash_post, bank_post, precheck_post, trial_post, complaint_post, claim_post, proof_post, parcel_post, transport_post, freight_post, transit_post,
            booking_post, invoice_post, customs_post, remnant_post, collection_post)):
        secondary = action
        try:
            invalid = save_step(request, order, secondary, limited)
        except ValidationError as exc:
            ctx[secondary+"_form"].add_error(None, exc)
        else:
            if invalid is None:
                fragment = "parcels" if parcel_post else secondary
                return saved_redirect(request, order, tab, secondary + "_saved", fragment)
            ctx[secondary+"_form"] = invalid
    elif export_post:
        invalid = trade_export.record(request, order)
        if invalid is None:
            return saved_redirect(request, order, tab, "export_saved", "export-milestones", **export_return)
        ctx["export_form"] = invalid
    elif lookup_post:
        name_form = ctx["name_form"]
        if request.POST.get("revision") != str(order.revision):
            name_form.add_error(None, "订单已更新，请刷新后重新比对。")
        elif name_form.is_valid():
            ctx["name_result"] = name_form.result
    elif reusing:
        form = ctx["reuse_form"]
        if form.is_valid():
            try:
                transfer_lot(request.user, order, request.POST.get("revision"), form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return saved_redirect(request, order, tab, "transferred", "reuse")
    elif checking_bill:
        form = ctx["bill_form"]
        if form.is_valid():
            try:
                require(request.POST.get("revision") == str(order.revision), "本单已更新，请刷新后重新算料。")
                ctx["bill"] = bill_trial(s, form.cleaned_data)
                if action == "bill_book":
                    return purchase_draft(order, s, ctx["bill"])
            except ValidationError as exc:
                form.add_error(None, exc)
    elif ranking:
        match_form = ctx["match_form"]
        if match_form.is_valid():
            if request.POST.get("revision") != str(order.revision):
                match_form.add_error(None, "本单报价有更新，请刷新后核对。")
            else:
                ctx["ranked"] = compare_suppliers(s, ctx["vendor_stats"], match_form, request.user)
    elif action == "review_actuals":
        if limited or tab != "payment" or ctx["part"] != "shipping" or request.FILES:
            raise PermissionDenied
        ctx["actual_requested"] = True
    elif comparing_net:
        if bank.is_valid():
            ctx["bank_result"] = bank.result
    elif action == "split_overhead":
        if "overhead_form" not in ctx:
            raise PermissionDenied
        if ctx["overhead_form"].is_valid():
            ctx["overhead"] = ctx["overhead_form"].preview()
    elif tax_trial:
        tax_form = ctx["purchase_tax_form"]
        if tax_form.is_valid():
            ctx["purchase_tax"] = tax_form.result
    elif repricing:
        if trial.is_valid() and not trial.looking_up:
            if trial.cleaned_data["trial_orders"]:
                ctx["order_trials"] = batch_trial(trial.cleaned_data)
            elif order.currency == "CNY" and trial.cleaned_data["new_rate"] not in (1, None):
                trial.add_error("new_rate", "人民币结算时汇率应为 1。")
            else:
                ctx["price_trial"] = price_trial(s, trial.cleaned_data, currency=order.currency)
                ctx["order_trials"] = [ctx["price_trial"]]
    elif comparing:
        if check.is_valid():
            ctx["make_buy"] = compare(s, check.cleaned_data)
    elif matching:
        try:
            invalid = save_step(request, order, "settle", limited)
        except ValidationError as exc:
            ctx["settlement_form"].add_error(None, exc)
        else:
            if invalid is None:
                return redirect(f"{request.path}?order={order.pk}&tab=payable&matched=1")
            ctx["settlement_form"] = invalid
    elif action == "compare_loads":
        if "load_options" not in ctx:
            raise PermissionDenied
    elif checking_load:
        form = ctx["container_form"]
        if not load_current or request.POST.getlist("revision") != [str(order.revision)]:
            form.add_error(None, "版本号缺失、无效或本单已更新，请核对当前装箱清单后重新试算。")
        elif form.is_valid():
            if not s["packs"]:
                form.add_error(None, "请先登记装箱清单。")
            else:
                from .trade_load_options import checked_cargo
                packed, _ = checked_cargo(s)
                ctx["load"] = container_check(packed, form.cleaned_data)
                fees = form.cleaned_data["freight_total"]
                if fees is not None:
                    if ctx["unpacked"]:
                        form.add_error("freight_total", "还有未装箱的款式，请补齐后再分摊整批费用。")
                    else:
                        basis = form.cleaned_data["share_by"] or "cbm"
                        quantities = {k: int(r.details["qty"]) for k,r in s["items"].items()}
                        ctx["freight_shares"] = allocate_freight(packed, quantities, fees, basis)
                        ctx["freight_value"] = f"{fees:.2f}"
    elif changing_limit:
        form = ctx["limit_form"]
        if form.is_valid():
            try:
                change_carton_limit(request, order, form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                return saved_redirect(request, order, tab, "limit_saved", "carton-limit")
    elif request.method=="POST":
        if tab == "pack" and action == "preview_marks":
            require(str(order.revision) == request.POST.get("revision"), "本单已更新，请刷新后重新核对。")
            form = ctx["form"] = step_form(tab, picks, request.POST)
            form.fields["marks"].required = False
            if form.is_valid():
                with localcontext() as precision:
                    precision.prec = 64
                    marks = validate(order, dict(form.cleaned_data), tab, s)["mark_rows"]
                    ctx["mark_preview"] = mark_proofs(marks, s["items"], "款式记录")
            form.fields["marks"].required = True
        elif proposing:
            if ctx.get("proposal"):
                initial["feasibility"] = ctx["proposal"]["note"]
        elif action == "read_terms":
            if tab != "design" or limited:
                raise PermissionDenied
            from .trade_term_review import preview as term_preview
            initial = term_preview(request, order, ctx)
        elif action=="preview" and tab in _SHEET_TABS:
            _sheet_store(request, sheet_key)
            # Preview posts only a file, not the separate order form below it.
            try:
                require(len(request.FILES.getlist("sheet")) <= 1, "请重新选择一份表格。")
                ctx["preview"] = preview(request.FILES.get("sheet"), tab)
                ctx["sheet_codes"], ctx["sheet_costs"] = _sheet_issue(request, sheet_key, order, ctx["preview"])
                hints = ctx["preview"][0].get("buyer_hints") if ctx["preview"] else None
                if hints and not limited:
                    from .policy import capability_policy as current_caps
                    from .customer_routes import matching_marks
                    caps = current_caps(request.user)
                    if caps["owner_tools"] and caps["customer_insights"]:
                        ctx["mark_matches"],ctx["more_marks"] = matching_marks(request.user,hints)
            except ValidationError as exc:
                ctx["warning"] = " ".join(exc.messages)
                ctx["sheet_error"] = True
        elif action=="prefill" and tab in _SHEET_TABS:
            initial = {k:request.POST.get(k,"") for k in SECTIONS[tab][1] if k in request.POST}
            if tab == "material":
                ctx.pop("material_seed", None)
                if not initial.get("unit_price"):
                    ctx["warning"] = "本行没有可用单价，请补填采购单价后保存。"
        else:
            if action is not None:
                raise PermissionDenied
            source = (ctx.get("sheet_review") or {}).get("source")
            outcome = save_step(request, order, tab, limited, sheet_source=source)
            if outcome is None or isinstance(outcome, TradeStep):
                if ctx.get("sheet_review"):
                    _sheet_store(request, sheet_key)
                extra = {"sheet_return": outcome.pk} if outcome is not None else {}
                if ctx.get("route_key"):
                    return saved_redirect(request, order, tab, "saved", "routes", route=ctx["route_key"], **extra)
                return saved_redirect(request, order, tab, "saved", "", **extra)
            ctx["form"] = outcome
    if tab == "design":
        # Both workbook suggestions and copied rows require a fresh original check.
        initial.pop("other_barcodes", None)
    if tab == "cost" and not limited and request.GET.get("roll") == "1" and "copy" not in request.GET:
        initial.setdefault("roll_basis", "")
    if tab == "cost" and not limited and request.GET.get("roll") == "reverse" and "copy" not in request.GET:
        initial.update(roll_reverse="", source="反推估价", offer="")
    ctx["form"] = ctx.get("form") or step_form(tab, picks, initial=ctx.get("resume_payment", initial),
                                                 allow_allocation=not limited)
    if tab == "cost" and any(getattr(r, "review_fees", None) for r in s["groups"]["offer"] if not r.exclusion):
        ctx["form"].extra_open = True
    if ctx.get("suggest_field"):
        ctx["form"].fields[ctx["suggest_field"]].widget.attrs["list"]="trade-picks"
    return None


def unavailable_quote(request, title):
    return render(request, "enterprise_portal/trade.html", {
        "title": title, "quote_unavailable": True,
    }, status=404)


def _order_list_filters(q, page, step):
    """Rebuild only same-pane search parameters, never a destination or a form action."""
    filters = {}
    if q:
        filters["q"] = q.strip()[:100]
    if re.fullmatch(r"[1-9][0-9]{0,8}", str(page)) and int(page) > 1:
        filters["page"] = page
    if step in ("cost", "material", "stock"):
        filters["step"] = step
    return filters


def _inspection_links(history, selected):
    """Only link the saved origin in this visible order, item and rework sequence."""
    pending = {}
    found = False
    for row in reversed(history):
        item = row.details.get("item")
        decision = row.details.get("decision")
        if decision == "待返工":
            # outgoing_inspection stores the first failure in a consecutive series.
            pending.setdefault(item, row)
            continue
        origin = pending.pop(item, None)
        if decision != "复检通过":
            continue
        ref = row.details.get("rework_from")
        if not item or type(ref) is not int or origin is None or ref != origin.pk:
            row.review_result = "复检通过 · 返工记录待核对"
            continue
        row.rework_ref = f"{row.pk}-{ref}"
        row.rework_from = ref
        if selected == [row.rework_ref]:
            row.inspection_selected = True
            origin.inspection_return = row.pk
            found = True
    return found


@never_cache
@csrf_protect
@require_http_methods(["GET","POST"])
@trade_domains.phase_writes
def trade_page(request, *, part):
    user = request.user
    if not is_verified_enterprise_session(request) or request.headers.get("Sec-Fetch-Site") in {"cross-site","same-site"}:
        raise PermissionDenied
    title, allowed = PARTS[part]
    erp_context.check_query(request)
    domains = trade_domains.Domains()
    if "domains" in request.GET.getlist("report"):
        if part != "operations" or not can_view_business_workflows(user):
            raise PermissionDenied
        return trade_domains.settings_page(request, trade_domains.for_owner(user.pk))
    if "from_design" in request.GET:
        if (part != "operations" or set(request.GET) != {"order", "tab", "from_design"}
                or not request.GET["order"] or request.GET["tab"] != "material"
                or any(len(v) != 1 for _, v in request.GET.lists())):
            raise PermissionDenied
    if "redacted" in request.GET or "redacted_copy" in request.POST:
        from .trade_redacted_copy import redacted_copy
        return redacted_copy(request, part)
    if "cash_health" in request.GET.getlist("report"):
        if part != "operations" or request.method != "GET" or not can_view_business_workflows(user):
            raise PermissionDenied
        from .trade_cash_health import cash_health_page
        return cash_health_page(request)
    if {"turnover", "turnover-pin"}.intersection(request.GET.getlist("report")):
        if part != "operations" or not can_view_business_workflows(user):
            raise PermissionDenied
        from .turnover_review import review
        return review(request, timezone.localdate())
    if {"shop_card", "card_revision", "card_day"}.intersection(request.GET):
        if (request.method != "GET" or part not in ("operations", "tasks")
                or set(request.GET) != {"order", "tab", "shop_card", "card_revision", "card_day"}
                or not request.GET["order"] or request.GET["tab"] not in ("report", "plan")
                or (part == "tasks" and request.GET["tab"] != "report")
                or any(len(values) != 1 for _, values in request.GET.lists())):
            raise PermissionDenied
    if "rework_ref" in request.GET:
        if part != "shipping" or request.method != "GET":
            raise PermissionDenied
        if (request.GET.getlist("tab") != ["quality"] or not request.GET.get("order")
                or set(request.GET) - {"order", "tab", "rework_ref", "list_q", "list_page"}
                or any(len(request.GET.getlist(k)) != 1 for k in request.GET if k != "rework_ref")):
            return HttpResponseBadRequest("抽检链接不完整或不唯一，请从出货与收款重新选择订单。")
    if "sheet_ref" in request.GET:
        # A reference is a read-only destination. Never dispatch a mixed request.
        if (request.method != "GET" or part == "tasks" or set(request.GET) != {"order", "tab", "sheet_ref"}
                or any(len(request.GET.getlist(k)) != 1 for k in request.GET)
                or not request.GET["order"] or request.GET["tab"] not in _SHEET_TABS
                or not re.fullmatch("[1-9][0-9]{0,17}", request.GET["sheet_ref"])):
            raise PermissionDenied
    if "scope" in request.GET:
        # Use the existing POST-only display report so older servers refuse this GET.
        # Never fall through to the ordinary order page or a write action on mixed requests.
        if part != "operations" or not can_view_business_workflows(user):
            raise PermissionDenied
        from .trade_display import masked_overview
        return masked_overview(request)
    limited = part=="tasks"
    if limited:
        if not trade_member(user):
            if request.method == "GET" or _is_report_form_navigation(request):
                return render(request, "enterprise_portal/portal_access_denied.html", status=403)
            raise PermissionDenied
        active = trade_domains.active_assignments(user)
        orders = TradeOrder.objects.filter(pk__in=active.values("order_id"))
        if not orders.exists():
            # An already open tab can outlive the last assignment. Keep the
            # denial and never look up the order supplied by the old tab.
            return render(request, "enterprise_portal/trade.html", {
                "title": title, "no_assignments": True,
            }, status=403)
    else:
        if not can_view_business_workflows(user):
            if request.method == "GET" and part == "operations":
                return render(request, "enterprise_portal/portal_access_denied.html", status=403)
            raise PermissionDenied
        if not (part == "operations" and request.method == "GET"
                and request.GET.getlist("report") == ["practice"]
                and not {"order", "tab", "workspace"}.intersection(request.GET)):
            domains = trade_domains.for_owner(user.pk)
        if part == "operations" and not domains.production:
            title = "销售与订单"
        if not domains.accepts(request, part):
            return trade_domains.unavailable(request)
        orders = TradeOrder.objects.filter(owner=user)
    if "workspace" in request.GET or (limited and request.method == "GET" and not request.GET):
        from .erp_workspace import workspace
        return workspace(request, orders, part, PARTS, domains)
    # A member link can default to the first assigned duty, including reporting.
    # Never pick the last of multiple targets, even for a preview or receipt GET.
    requested_tabs = request.GET.getlist("tab")
    if "reconcile" in requested_tabs:
        if (requested_tabs != ["reconcile"] or part not in ("shipping", "tasks")
                or not request.GET.get("order") or len(request.GET.getlist("order")) != 1
                or set(request.GET) - {"order", "tab", "list_q", "list_page", "erp_return"}
                or (request.method == "POST" and request.POST.getlist("action") != ["finance_review"])):
            raise PermissionDenied
    if (part in ("tasks", "operations") and ("report" in requested_tabs or (limited and not requested_tabs))
            and (len(request.GET.getlist("order")) > 1 or len(requested_tabs) > 1)):
        return render(request, "enterprise_portal/trade.html", {
            "title": title, "ambiguous_report": True, "limited": limited,
        }, status=400)
    actions = request.POST.getlist("action")
    if "export_order" in request.POST and (part != "shipping" or actions != ["export_record"]
            or request.GET.getlist("tab") != ["ship"] or len(request.GET.getlist("order")) != 1):
        raise PermissionDenied
    if part == "shipping" and request.method == "POST" and "month_accountant" in actions:
        from .trade_accountant import accountant_export
        return accountant_export(request)
    if "actual_order" in request.POST and (actions != ["review_actuals"] or part != "shipping"
            or request.GET.getlist("tab") != ["payment"] or len(request.GET.getlist("order")) != 1):
        raise PermissionDenied
    # On an order's lead form "action" can be arbitrary free text.
    lookup_without_order = "price_lookup" in actions and not request.GET.get("order")
    if ("trial_orders" in request.POST or "trial_search" in request.POST or lookup_without_order) and (
            part != "operations" or actions not in (["price_trial"], ["price_lookup"]) or
            len(request.POST.getlist("trial_search")) > 1 or
            request.GET.getlist("tab") != ["cost"] or len(request.GET.getlist("order")) != 1 or
            not request.GET["order"] or "report" in request.GET or "directory" in request.GET):
        raise PermissionDenied
    if "practice" in request.GET.getlist("report"):
        if part != "operations" or request.method != "GET":
            raise PermissionDenied
        from .trade_practice import practice
        return practice(request.GET)
    if "display" in request.GET.getlist("report") or "selected_order" in request.POST:
        if part not in ("operations","shipping"):
            raise PermissionDenied
        from .trade_display import masked_order
        return masked_order(request, orders, part)
    ctx = dict(title=title,part=part,limited=limited,new=NewOrder(),today=timezone.localdate(),domains=domains)
    if "balance" in request.GET or ("balance_preview" in actions and request.GET.get("tab") == "report"):
        if (part != "operations" or request.method not in ("GET", "POST")
                or set(request.GET) != {"order", "tab", "balance"}
                or request.GET.getlist("tab") != ["report"] or request.GET.getlist("balance") != ["1"]
                or len(request.GET.getlist("order")) != 1
                or (request.method == "POST" and actions != ["balance_preview"])):
            raise PermissionDenied
        from .trade_balance import balance
        try:
            order_id = uuid.UUID(request.GET["order"])
        except ValueError:
            raise Http404
        return balance(request, get_object_or_404(orders, pk=order_id), ctx["today"])
    if "equipment" in request.GET.getlist("report"):
        if part != "operations" or limited:
            raise PermissionDenied
        from .trade_equipment import equipment
        return equipment(request, ctx)
    if request.GET.get("report") == "recall":
        if part!="operations":
            raise PermissionDenied
        if "swatches" in request.POST:
            from .trade_recall import swatch_page
            return swatch_page(request)
        from .trade_recall import recall
        ctx.update(title="历史查找",**recall(request,ctx["today"]))
        return render(request,"enterprise_portal/trade.html",ctx)
    if request.GET.get("report") == "risks":
        if part!="operations" or (request.method!="GET" and request.POST.get("action")!="forecast"):
            raise PermissionDenied
        from .trade_risks import agenda, board, workshop
        from .customer_followups import reorder_review
        from .policy import capability_policy
        cash_context(request,ctx)
        caps = capability_policy(user)
        if caps["customer_insights"]:
            ctx["reorders"]=reorder_review(user,ctx["today"],request.GET.get("review"))
            if caps["owner_tools"]:
                from .customer_routes import seasonal_review
                ctx["seasonal"] = seasonal_review(user,ctx["today"])
        ctx["agenda"]=agenda(user,ctx["today"],request.GET)
        ctx["workshop"]=workshop(user,ctx["today"],request.GET.get("process",""))
        ctx.update(title="经营总览",risks=board(user,ctx["today"],request.GET))
        return render(request,"enterprise_portal/trade.html",ctx)
    if request.GET.get("report") == "retail":
        if part != "operations" or limited:
            raise PermissionDenied
        from .retail_observations import market
        return market(request,ctx)
    if request.GET.get("report") == "styles":
        if part != "operations":
            raise PermissionDenied
        from .trade_style_report import style_context
        ctx.update(title="同类款式与价格", **style_context(request))
        return render(request, "enterprise_portal/trade.html", ctx)
    if request.GET.get("report") == "readiness":
        if part != "operations" or request.method != "GET":
            raise PermissionDenied
        from .trade_readiness import watch_context
        from django.utils.cache import add_never_cache_headers
        watch_context(request, ctx, summary=request.GET.get("summary") == "1")
        template = "trade_ready_watch" if "X-Readiness-Scope" in request.headers else "trade"
        response = render(request, f"enterprise_portal/{template}.html", ctx)
        add_never_cache_headers(response)
        return response
    if request.GET.get("report") == "channels":
        if part != "operations":
            raise PermissionDenied
        form = ChannelTrial(request.POST if request.method == "POST" else None)
        ctx.update(title="获客渠道与费用", channel_form=form)
        if not form.is_bound:
            ctx["channel_report"] = channel_report(user, form.today.replace(day=1), form.today)
        elif form.is_valid():
            ctx["channel_report"] = channel_report(user, **form.cleaned_data)
        return render(request, "enterprise_portal/trade.html", ctx)
    if request.GET.get("report") == "samples":
        if part != "operations" or request.method != "GET":
            raise PermissionDenied
        ctx.update(title="寄样与转单", parcel_report=parcel_report(user, ctx["today"]))
        return render(request, "enterprise_portal/trade.html", ctx)
    if "directory" in request.GET:
        if part!="operations":
            raise PermissionDenied
        return contacts.directory(request,request.GET["directory"])
    if part=="operations":
        ctx["buyers"]=contacts.picks(user,"buyers")
        ctx["new"] = NewOrder(request.POST if request.method == "POST" else None)
        if "quote" in request.GET and "order" not in request.GET:
            try:
                source = ctx["source"] = trade_quote.selection(request)
            except Http404:
                return unavailable_quote(request, title)
            ctx["new"] = QuotedOrder(request.POST if request.method == "POST" else None, initial={
                "customer":source["quote"]["customer_label"], "currency":source["quote"]["quote_currency"]})
        ctx["new"].fields["customer"].widget.attrs["list"]="buyer-picks"
        ctx["new_open"]=bool(request.GET.get("new") or request.GET.get("buyer"))
        if request.GET.get("buyer") and "source" not in ctx:
            buyer=contacts.card_for(user,"buyers",request.GET["buyer"])
            if buyer.status in contacts.INACTIVE:
                raise PermissionDenied
            ctx["new"].initial.update(customer=buyer.label,market=buyer.area)
        if not request.GET.get("order"):
            if request.GET.get("vendor") or request.GET.get("staff"):
                field,book,step=("vendor","suppliers","offer") if request.GET.get("vendor") else ("staff","staff","plan")
                card=contacts.card_for(user,book,request.GET[field])
                if contacts.selectable(card):
                    ctx["selection"]=card
                    ctx["params"]=f"&tab={step}&{field}={card.pk}"
                    ctx["clear_search"] = f"?{field}={card.pk}"
                    if field == "vendor" and request.GET.get("supply_for"):
                        group = contacts.supplier_group(request, card)
                        if not group:
                            raise PermissionDenied
                        ctx["supply_for"] = group.material
                        suffix = "&" + urlencode({"supply_for": group.material})
                        ctx["params"] += suffix
                        ctx["clear_search"] += suffix
                else:
                    ctx["warning"] = contacts.selection_warning(card)
            else:
                step = request.GET.get("step")
                step_titles = {
                    "cost": "成本与售价", "material": "备料与采购",
                    "stock": "库存与收发料", "documents": "核对单据",
                }
                if step in step_titles and "source" not in ctx:
                    ctx.update(title=step_titles[step], step=step,
                               params="&tab=" + step, clear_search="?step=" + step)
    ref = request.GET.get("order","")
    if not ref:
        if part == "operations":
            if domains.production and request.method == "GET" and not request.GET:
                from .trade_readiness import watch_context
                watch_context(request, ctx, summary=True)
            from .models import WorkshopMachine
            ctx["machines_due"] = WorkshopMachine.objects.filter(owner=user, next_service__lte=ctx["today"]).count()
        if (part == "shipping" and request.method == "POST"
                and {"month_book", "month_evidence"}.intersection(request.POST.getlist("action"))):
            from .trade_month_evidence import month_export
            return month_export(request)
        if part == "shipping" and (request.method == "GET" or request.POST.get("action") == "forecast"):
            cash_context(request,ctx)
        elif request.method=="POST":
            if part!="operations":
                raise PermissionDenied
            form = ctx["new"]
            if form.is_valid():
                try:
                    with transaction.atomic():
                        values = form.cleaned_data.copy()
                        if "source" in ctx:
                            selected = trade_quote.selection(request, lock=True)
                            trade_quote.check_selection(selected, values["due"])
                            trade_quote.check_conversion(request, selected, values["number"])
                            values.pop("confirm_quote")
                            values.update(quote_revision=selected["revision"], quote_tier=selected["tier_number"])
                        order = TradeOrder.objects.create(owner=user, **values)
                    return redirect(f"{request.path}?order={order.pk}&tab=design")
                except Http404:
                    return unavailable_quote(request, title)
                except ValidationError as exc:
                    form.add_error(None, exc)
                except IntegrityError:
                    form.add_error("number","单号已使用，请打开原单或换一个新编号。")
        if "source" in ctx:
            ctx["new_open"] = True
            ctx["converted"] = trade_quote.converted_orders(user, ctx["source"])
        q=ctx["q"]=request.GET.get("q","").strip()[:100]
        if q:
            condition=Q(number__icontains=q)
            if not limited:
                condition |= Q(customer__icontains=q)
            orders=orders.filter(condition)
        from django.core.paginator import Paginator
        if limited:
            own_duties = active.only("order_id", "duty").order_by("pk")
            orders = orders.only("number", "due", "updated").prefetch_related(
                Prefetch("assignments", queryset=own_duties, to_attr="my_tasks"))
        else:
            orders = orders.prefetch_related("steps")
        list_get = (request.method == "GET" and not limited and "selection" not in ctx
                    and "source" not in ctx and not ctx.get("new_open") and ctx.get("step") != "documents")
        try:
            page = Paginator(orders, 20).get_page(request.GET.get("page"))
            if list_get:
                # Evaluate this slice and its prefetched steps before rendering any empty state.
                page.object_list = list(page.object_list)
        except OperationalError:
            if not list_get:
                raise
            filters = _order_list_filters(q, request.GET.get("page"), ctx.get("step"))
            return render(request, "enterprise_portal/trade.html", {
                "title": title, "order_list_retry": urlencode(dict(filters, retry_list=1)),
            }, status=503)
        ctx["page"] = page
        if list_get:
            ctx["list_reloaded"] = request.GET.getlist("retry_list") == ["1"]
            if q or page.number > 1:
                filters = _order_list_filters(q, page.number, ctx.get("step"))
                ctx["list_suffix"] = "&" + urlencode({"list_" + k: v for k, v in filters.items()})
        for o in page:
            if limited:
                o.work="、".join(DUTIES[a.duty] for a in o.my_tasks)
            else:
                s=state(o)
                o.work=s["phase"]
                o.status=s["shipment"] if s["shipment"]!="未订舱" and s["shipment"]!=o.work else ""
                o.notices=contacts.owner_alerts(s)[:3]
                o.next=s["lead"].get("next_date")
                o.balance=s["balance"] if s["contract"] else None
                o.excess=s["excess"]
    else:
        try:
            order=ctx["order"]=get_object_or_404(orders,pk=uuid.UUID(ref))
        except (ValueError, Http404):
            if limited:
                return render(request, "enterprise_portal/trade.html", {
                    "title": title, "task_unavailable": True,
                }, status=404)
            return render(request, "enterprise_portal/trade.html", {
                "title": title, "order_unavailable": True,
            }, status=404)
        if not limited and request.method == "GET" and ("list_q" in request.GET or "list_page" in request.GET):
            filters = _order_list_filters(request.GET.get("list_q"), request.GET.get("list_page"),
                                          request.GET.get("list_step") if part == "operations" else None)
            if filters:
                ctx["order_list_return"] = urlencode(filters)
                ctx["list_suffix"] = "&" + urlencode({"list_" + k: v for k, v in filters.items()})
        if not limited and request.GET.get("tab") == "documents":
            from .trade_documents import documents
            return documents(request, order)
        if limited:
            domains = ctx["domains"] = trade_domains.for_owner(order.owner_id)
            if not domains.accepts(request, part) or (domains.mode != "both" and
                    request.method == "POST" and "tab" not in request.GET):
                return trade_domains.unavailable(request, member=True)
        tabs = [key for key in allowed.split() if domains.allows(key)]
        if limited:
            duties=set(active.filter(order=order).values_list("duty",flat=True))
            tabs=[t for t in tabs if t in duties]
        if not tabs:
            raise PermissionDenied
        # Explicit links keep a changed default from reinterpreting an old form.
        if (request.method == "GET" and "tab" not in request.GET and domains.mode != "both"
                and (limited or not domains.allows(allowed.split()[0]))):
            return redirect(f"{request.path}?order={order.pk}&tab={tabs[0]}" + ctx.get("list_suffix", ""))
        tab=ctx["tab"]=request.GET.get("tab",tabs[0])
        if tab not in tabs:
            if limited:
                return render(request, "enterprise_portal/trade.html", {
                    "title": title, "task_unavailable": True,
                }, status=403)
            return render(request, "enterprise_portal/trade.html", {
                "title": title, "step_unavailable": True,
            }, status=403)
        if tab == "reconcile":
            from .trade_reconciliation_views import reconciliation
            return reconciliation(request, order, limited, tabs)
        if "sheet_ref" in request.GET:
            step = get_object_or_404(order.steps, pk=request.GET["sheet_ref"], kind=tab, actor=user)
            source = _saved_sheet_source(step)
            if not source:
                raise Http404
            return render(request, "enterprise_portal/trade.html", {
                "title": title, "order": order, "tab": tab, "heading": SECTIONS[tab][0],
                "sheet_origin": source, "source_step": step,
            })
        if "shop_card" in request.GET:
            from .trade_shop_card import shop_card
            return shop_card(request, order, limited, ctx["today"])
        if "erp_sheet" in request.GET:
            from .trade_erp import sheet
            return sheet(request, order, tab, limited)
        if "seal_photo" in request.GET:
            if limited or tab != "sample" or part != "operations":
                raise PermissionDenied
            from .trade_samples import read_seal
            return read_seal(request, order)
        if "workshop_image" in request.GET:
            if tab not in ("report", "plan") or part not in ("operations", "tasks"):
                raise PermissionDenied
            from .trade_workshop_images import read_image
            return read_image(request, order, state(order), limited)
        if len(request.POST.getlist("action")) > 1 or len(request.POST.getlist("revision")) > 1:
            if not limited and tab == "pack" and actions == ["check_load"]:
                return render(request, "enterprise_portal/trade.html", {
                    "title": title, "load_retry_order_id": order.pk,
                }, status=403)
            raise PermissionDenied
        # On the lead form "action" is the user's follow-up note, never a command.
        action = None if tab == "lead" else request.POST.get("action")
        if "term_token" in request.POST or "term_reviewed" in request.POST:
            if (limited or tab != "design" or action is not None or "sheet_ticket" in request.POST or
                    "sheet_row" in request.POST or not request.POST.get("term_token")):
                raise PermissionDenied
            ctx["term_token"] = request.POST["term_token"]
        if "sheet_ticket" in request.POST or "sheet_row" in request.POST:
            if tab not in _SHEET_TABS:
                raise PermissionDenied
            key = _sheet_key(request, part, order, tab)
            ctx["sheet_review"] = _sheet_review(request, key, order, tab, action)
            if not ctx["sheet_review"]:
                return render(request, "enterprise_portal/trade.html", {
                    "title": title, "sheet_retry_order_id": order.pk, "tab": tab,
                }, status=400)
        if "idle" in request.GET or action in ("idle","idle_cancel"):
            if tab!="report" or request.GET.get("idle")!="1":
                raise PermissionDenied
            from .trade_downtime import downtime
            return downtime(request,order,limited)
        if "inspection" in request.GET or action in ("floor_check", "floor_review"):
            if tab != "report" or request.GET.get("inspection") != "1":
                raise PermissionDenied
            from .trade_site_checks import inspections
            return inspections(request, order, limited)
        if "floor" in request.GET or action in ("floor_move", "floor_receipt", "floor_layout", "floor_verify"):
            if tab != "report" or request.GET.get("floor") != "1":
                raise PermissionDenied
            from .trade_floor import floor
            return floor(request, order, limited)
        if "wages" in request.GET or action in ("work_rate", "wage_benchmark"):
            if (limited or tab != "report" or request.GET.get("wages") != "1" or
                    (request.method == "POST" and action not in ("work_rate", "wage_benchmark"))):
                raise PermissionDenied
            from .trade_wages import wage_review
            return wage_review(request, order)
        ctx.update(tabs=[(k, "应收应付核销" if k == "reconcile" else SECTIONS[k][0]) for k in tabs],
                   heading=SECTIONS[tab][0],hint=HINT[tab])
        s = state(order)
        if "from_design" in request.GET:
            selected = next((k for k, row in s["items"].items()
                             if str(row.pk) == request.GET["from_design"]), None)
            if selected is None or ("item" in request.POST and request.POST.getlist("item") != [selected]):
                return render(request, "enterprise_portal/trade_domains.html", {
                    "title": "请重新选择本单款式", "retry_order": order.pk,
                }, status=409)
            ctx["handoff_item"] = selected
        if not limited:
            s["alerts"] = contacts.owner_alerts(s)
        erp_context.prepare(request, ctx, s)
        _mark_previous_customer(s["groups"], tab)
        if "visit" in request.POST:
            if limited or tab != "lead" or part != "operations" or len(request.GET.getlist("order")) != 1:
                raise PermissionDenied
            from .trade_visit import save_visit
            result = save_visit(request, order, ctx)
            if result is not None:
                return result
            ctx["form"] = step_form(tab, choices_for(s, tab, user))
            ctx.update(s)
            return render(request, "enterprise_portal/trade.html", ctx, status=ctx["visit_status"])
        if not limited and tab == "lead" and request.method == "GET":
            from .trade_visit import visit_context
            ctx.update(visit_context(user, order, s))
        if tab == "report" and action is None and "report_review" in request.POST:
            # Keep the review unchecked on field and business validation failures.
            ctx["report_review"] = True
        try:
            if action and action.startswith("erp_"):
                from .trade_erp import record
                return record(request, order, tab, limited, action)
            result=order_context(request,order,tab,limited,ctx,s,action)
            if result is not None:
                return result
        except _ReportAccessLost:
            if _is_report_form_navigation(request):
                return render(request, "enterprise_portal/portal_access_denied.html", status=403)
            raise
        except _PaymentSnapshotChanged:
            # Do not rebind a confirmation to a newer revision or display the old balance.
            return render(request, "enterprise_portal/trade.html", {
                "title": title, "payment_retry_order_id": order.pk, "tab": tab,
            })
        except (ValidationError, OwnerQuoteError, DecimalException) as exc:
            if tab == "release" and getattr(exc, "code", None) == "bl_finance":
                ctx["bl_issue"] = exc.messages[0]
            if tab == "report" and getattr(exc, "code", None) == "report_review":
                ctx["report_review"] = True
            ctx["warning"]=" ".join(exc.messages) if isinstance(exc,ValidationError) else (
                str(exc) if isinstance(exc,OwnerQuoteError) else "数值过大，请核对数量与金额。")
            ctx["form"] = step_form(tab, choices_for(s, tab, None if limited else request.user, reporter=request.user if limited else None), request.POST,
                                    allow_allocation=not limited)
        if tab == "payment" and request.method == "POST":
            if action == "cash_review" and ctx.get("cash_review_form") is not None:
                # A failed confirmation must never carry consent forward to a different set of rows.
                review = ctx["cash_review_form"]
                review.data = review.data.copy()
                review.data.pop("confirmed", None)
                ctx["review_again"] = True
            elif action is None and request.POST.get("revision") != str(order.revision):
                ctx["payment_recheck"] = True
                ctx["payment_old_revision"] = request.POST.get("revision", "")
        if not limited:
            ctx.update(s)
            if tab == "contract" and not s["contract"]:
                from .supplier_checks import quantity_review
                ctx["quantity_review"] = quantity_review(order, s)
            ctx["assignments"]=[(a.member.username, DUTIES[a.duty] + ("" if domains.allows(a.duty) else "（已暂停）"))
                                for a in order.assignments.select_related("member")]
            if tab == "assign" and not domains.production:
                ctx["form"].fields["duty"].choices = [
                    (k, v if domains.allows(k) else v + "（已暂停，仅可撤回）") for k, v in DUTIES.items()]
            if tab == "release":
                from .trade_bl_release import release_context
                release_context(order, user, s, ctx)
            if tab == "release" and s["released"]:
                from .trade_evidence import BillReleaseReview
                bill_review = BillReleaseReview(order.owner_id)
                for step in s["rows"]:
                    bill_review.record(step)
                ctx["release_snapshot"] = bill_review.release.details
                ctx["bill_notes"] = bill_review.notes()
            ctx["total"] = packing_totals(s["packs"])
            if ctx["total"] is None:
                ctx["carton_issue"] = carton_range_issue(s["packs"])
            if tab == "review":
                sources = {str(p.pk): p for p in s["groups"].get("proof", ())}
                for code, item in s["items"].items():
                    item.review_points = []
                    ids = getattr(item, "proof_ids", ())
                    for index, point in enumerate(getattr(item, "proof_checks", ())):
                        source = proof_source(sources, ids[index], code, point) if index < len(ids) else None
                        if source and source.details.get("design_id") is None:
                            source = None
                        item.review_points.append((point, source))
        elif tab in ("review","stock","material"):
            ctx["materials"]=s["materials"]
            if tab in ("review","material"):
                ctx["items"]=s["items"]
        elif tab=="design":
            ctx["items"]=s["items"]
        elif tab=="report":
            ctx["plans"]=s["plans"]
        elif tab=="payment":
            if s["payment_issue"]:
                ctx["alerts"] = ["本单流水待核对，请联系负责人。"]
            else:
                ctx.update(paid=s["paid"],balance=s["balance"],excess=s["excess"],contract=s["contract"])
        if tab == "stock" or (not limited and tab in ("material", "review", "plan")):
            # Latest disposition per material/lot. Sample counts are not stock quantities.
            held = []
            for row in s["inspection_lots"].values():
                if row["inspection"] != "待复检":
                    continue
                mat = s["materials"].get(row["material"])
                held.append(dict(row, stock_unit=mat.details["unit"] if mat else ""))
                if mat:
                    try:
                        amount = SECTIONS["stock"][1]["amount"].clean(row.get("amount"))
                    except ValidationError:
                        mat.held_unknown = True
                    else:
                        mat.held_amount = getattr(mat, "held_amount", 0) + amount
            if tab == "stock":
                ctx["held_lots"] = held
        if tab in ("plan", "report") and s["plans"]:
            ctx["shop_cards"] = s["approved"] and not s["released"] and s["shipment"] not in ("已出运", "已交提单副本")
            # Preserve every inspection checkpoint. Label its latest source on the task card only.
            revised = {r.details["item"] for r in s["groups"]["design"]
                       if r.pk != s["items"][r.details["item"]].pk}
            if revised:
                prior = {str(r.pk) for r in s["groups"]["proof"]
                         if r.details["design_id"] != s["items"][r.details["item"]].pk}
                for plan in s["plans"].values():
                    code = plan.details["item"]
                    if code in revised:
                        plan.design_revised = True
                        ids = getattr(s["items"][code], "proof_ids", ())
                        plan.previous_checks = {text for text, key in zip(plan.proof_checks, ids) if key.split(":", 1)[0] in prior}
            from .trade_workshop_images import image_context
            ctx["sample_images"] = image_context(order, s, not limited and tab == "plan")
        if not limited and tab in ("plan","report") and s["plans"]:
            from .trade_logic import schedule_collisions
            from .trade_support import SupportReview
            support = SupportReview(order, s, ctx["today"])
            from .trade_backplan import Backplan
            capacity = Backplan(order, s, ctx["today"], request.GET.getlist("resume_on"))

            def reserve(other):
                support.reserve(other)
                capacity.reserve(other)

            ctx["alerts"].extend(schedule_collisions(order, s, observe=reserve))
            ctx["backplan"] = capacity.summary()
            ctx["support_windows"] = support.windows()
            from .trade_report_materials import recovery_rows
            ctx["batch_recovery"] = list(recovery_rows(s))
            ctx["usage_comparison"] = list(usage_comparison(s))
        if not limited and tab in ("sample", "contract", "cost", "payment"):
            ctx["samples"] = sample_summary(s)
        if not limited and tab in ("cost", "payment"):
            from .trade_order_review import order_review
            ctx["order_review"] = order_review(order, s, ctx.get("source"))
            if tab == "payment" and ctx["order_review"]:
                from .trade_actuals import actuals
                ctx.update(actuals(order, s, request.POST if ctx.get("actual_requested") else None))
        if not limited and tab == "cost":
            from .trade_process_fees import fee_hints
            ctx["fee_hints"] = [(code, name, price) for code,item in s["items"].items()
                                for name,price in fee_hints(item.details.get("name",""))]
        if not limited and tab == "payment" and not s["payment_issue"]:
            from .expense_comparison import expense_ledger
            ctx["expense_ledger"] = expense_ledger(s, order.currency)
            ctx["expenses"] = expense_summary(s["groups"]["payment"])
        ctx["saved"] = ctx.get("trade_saved") == "saved"
        if not limited:
            next_step = dict(design="offer", offer="labor", labor="cost", cost="draft", draft="contract",
                             contract="material", material="review", review="stock", stock="plan", plan="report",
                             report="quality", quality="pack", pack="ship", payment="release").get(tab)
            if tab=="design" and order.quote_revision_id:
                next_step="material" if s["contract"] else "contract"
            if tab=="stock" and any(not r.issued for r in s["materials"].values()):
                next_step="stock"
            if tab=="ship":
                next_step="payment" if s["shipment"]=="已交提单副本" else "ship"
            if tab=="review" and not s["approved"]:
                next_step="material"
            if tab=="quality" and s["groups"]["quality"] and s["groups"]["quality"][-1].details["decision"]=="待返工":
                next_step="quality"
            if tab=="payment" and not s["can_release"]:
                next_step=None
            if not domains.sales and tab in ("design", "labor"):
                next_step = "labor" if tab == "design" else "material"
            if next_step and domains.allows(next_step):
                ctx["next_step"]=next_step
                ctx["next_title"]=SECTIONS[next_step][0]
                ctx["next_shipping"]=next_step in PARTS["shipping"][1].split()
        if tab == "quality" and (order.carton_limit is not None or any(
                item.details.get("code") or item.details.get("carton_code") for item in s["items"].values())):
            ctx["form"].extra_open = True
        history=[]
        if tab == "payment":
            from .trade_reconciliation_views import payment_feedback
            payment_feedback(order, s, user, limited)
        for row in reversed(s["groups"][tab]):
            if limited and row.actor_id!=user.pk:
                continue
            if not limited and tab in _SHEET_TABS and row.actor_id == user.pk:
                row.sheet_origin = _saved_sheet_source(row)
                # consume_save matched the full one-use URL, including the inserted PK.
                if ctx["saved"] and row.sheet_origin and request.GET.get("sheet_return") == str(row.pk):
                    ctx["saved_origin"] = row
            if tab == "pack" and row.details.get("confirmed_marks"):
                row.saved_mark_proofs = _saved_mark_proofs(row, s["groups"]["design"])
            row.pairs = []
            if tab == "payment" and not limited and row.details.get("receipt_total"):
                row.pairs.append(("整笔到账金额", row.details["receipt_total"]))
            if tab == "lead" and not limited and row.details.get("buyer_record_label"):
                row.pairs.append(("登记时的获客统计选择", row.details["buyer_record_label"]))
            for k, field in SECTIONS[tab][1].items():
                value = row.details.get(k)
                if value in (None, "", []) or k in ("confirm", "other_barcodes"):
                    continue
                if tab == "report" and k == "plan" and str(value) in s["plans"]:
                    plan = s["plans"][str(value)].details
                    value = f'{plan["item"]} · {plan["sequence"]} {plan["process"]} / {plan["station"]}'
                    row.report_operation = value
                elif isinstance(field, forms.MultipleChoiceField) and isinstance(value, list):
                    labels = dict(field.choices)
                    value = "、".join(str(labels.get(v,v)) for v in value)
                elif hasattr(field,"choices"):
                    value = dict(field.choices).get(value,value)
                label = field.label
                if tab == "cost" and row.details.get("roll_basis"):
                    from .trade_roll_cost import LABELS
                    if k in ("rent", "freight", "customs"):
                        continue  # Derived fields for trials, not manual charges.
                    label = LABELS.get(k, label)
                row.pairs.append((label, value))
            if row.details.get("other_barcodes"):
                row.pairs.append(("其他条码格式", "已核对客户原件"))
            for check, passed in row.details.get("proof_results", []):
                row.pairs.append(("产前样 · " + ("已核对通过" if passed else "未确认通过"), check))
            history.append(row)
        if tab == "quality":
            selected = request.GET.getlist("rework_ref")
            ctx["inspection_requested"] = bool(selected)
            ctx["inspection_found"] = _inspection_links(history, selected)
        prefetch_related_objects(history + ctx.get("limit_history", []),
                                 Prefetch("actor", queryset=get_user_model().objects.only("username")))
        # These production duties stop accepting entries at departure. Keep in-flight previews intact.
        if tab in ("design", "material", "review", "stock", "report") and s["shipment"] in ("已出运", "已交提单副本"):
            ctx["production_closed"] = (request.method == "GET" or "print_scope" in ctx or
                                        getattr(ctx.get("form"), "is_bound", False))
        ctx.update(history=history,copyable=tab in _REPEATABLE and not ctx.get("production_closed"),
                   sheets=tab in _SHEET_TABS)
        if tab == "report" or (tab == "assign" and domains.production) or s["groups"].get("erp_bom"):
            from .trade_erp import panel
            panel(request, ctx, s)
        erp_context.related(request, ctx, s)
    return render(request,"enterprise_portal/trade.html",ctx)
