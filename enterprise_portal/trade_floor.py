"""Record physical workshop handovers separately from counts, receipts and costing."""
from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, render

from .models import TradeOrder, TradeStep
from .policy import can_view_business_workflows, trade_member
from .save_confirmation import confirmed_redirect, consume_confirmation
from .trade_forms import choices, count, text
from .trade_logic import require, state


class Move(forms.Form):
    plan = forms.ChoiceField(label="交出工序与未交合格数")
    units = count("本次交出件数")
    zone = choices("暂存区", "半成品区 工位交接区 待检区 成品区")
    slot = text("实际位置，如架号和层号")
    sender = text("实际交出人或班组")
    tag = text("实物标识、批号或交接单号")


class Receive(forms.Form):
    movement = forms.ChoiceField(label="待接收批次")
    decision = forms.ChoiceField(label="处理结果", choices=[
        ("", "请核对实物"), ("接收", "整批接收"), ("退回", "整批已退回交出工位")])
    checked = count("实际点到件数", 0)
    receiver = text("实际核对人或班组")
    placement = text("接收后位置或退回原因及去向")


def handovers(s):
    options = {}
    for key, plan in s["plans"].items():
        d, dest = plan.details, plan.handoff
        target = f'{dest["process"]} · {dest["station"]}' if dest else "出货抽检"
        options[key] = dict(route=f'{d["item"]} · {d["process"]} · {d["station"]} → {target}', left=plan.done)
    # An incomplete historical check neither acknowledges nor returns the batch.
    receipts = {r.details["movement"]: r.details for r in s["groups"]["floor_receipt"]
                if r.details.get("decision") in ("接收", "退回") and r.details.get("movement")}
    pending, history = {}, []
    for step in s["groups"]["floor_move"]:
        key, data = str(step.pk), step.details
        receipt = receipts.get(key)
        if not receipt or receipt["decision"] == "接收":
            options[data["plan"]]["left"] -= data["units"]
        if not receipt:
            pending[key] = data
        history.append((key, data, receipt))
    return options, pending, history


def lock_for_work(request, order, limited, duty="report"):
    current = get_object_or_404(TradeOrder.objects.select_for_update(), pk=order.pk)
    if limited:
        if not trade_member(request.user) or not current.assignments.filter(member=request.user, duty=duty).exists():
            raise PermissionDenied
    elif current.owner_id != request.user.pk or not can_view_business_workflows(request.user):
        raise PermissionDenied
    require(request.POST.get("revision") == str(current.revision), "本单已更新，请刷新后重新核对。")
    return current


@transaction.atomic
def record(request, order, limited, kind, data):
    current = lock_for_work(request, order, limited)
    snapshot = state(current)
    require(not snapshot["released"], "已经放单，只可查看交接记录。")
    options, pending, history = handovers(snapshot)
    if kind == "floor_move":
        source = options.get(data["plan"])
        require(source and data["units"] <= source["left"], "交出数超过本工序未交的合格件数。")
        require(not any(d["tag"] == data["tag"] and (not r or r["decision"] == "接收")
                        for _, d, r in history if d["plan"] == data["plan"]),
                "同工序已交过这个标识的货，请核对批次。")
        data = dict(data, route=source["route"])
    else:
        shipment = pending.get(data["movement"])
        require(shipment, "这一批已处理，请刷新。")
        require(data["decision"] == "退回" or data["checked"] == shipment["units"],
                "点数不符，请重新核对。整批退回后才能按实物重新交接。")
    TradeStep.objects.create(order=current, actor=request.user, kind=kind, details=data)
    current.revision += 1
    current.save(update_fields=["revision","updated"])


def floor(request, order, limited):
    s = state(order)
    options, pending, history = handovers(s)
    action = request.POST.get("action")
    move = Move(request.POST if action == "floor_move" else None)
    receive = Receive(request.POST if action == "floor_receipt" else None)
    move.fields["plan"].choices = [("", "请选择工序")] + [
        (k, f'{v["route"]} · 未交 {v["left"]} 件') for k, v in options.items() if v["left"] > 0]
    receive.fields["movement"].choices = [("", "请选择批次")] + [
        (k, f'#{k} · {v["tag"]} · {v["route"]} · {v["units"]} 件') for k,v in pending.items()]
    if request.method == "POST":
        if action not in ("floor_move", "floor_receipt") or s["released"]:
            raise PermissionDenied
        form = move if action == "floor_move" else receive
        if form.is_valid():
            try:
                record(request, order, limited, action, form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                url = f"{request.path}?order={order.pk}&tab=report&floor=1&saved=1"
                revision = int(request.POST["revision"]) + 1
                return confirmed_redirect(request, f"{url}&save_revision={revision}", key="trade_floor")
    saved = (consume_confirmation(request, key="trade_floor")
             and request.GET.get("save_revision") == str(order.revision))
    return render(request, "enterprise_portal/trade_floor.html", dict(
        order=order, saved=saved, move=move, receive=receive, history=history[::-1], pending=len(pending), released=s["released"]))
