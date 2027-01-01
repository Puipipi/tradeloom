"""Record physical workshop handovers separately from counts, receipts and costing."""
import unicodedata

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404, render

from .models import TradeOrder, TradeStep
from .policy import can_view_business_workflows, trade_member
from .save_confirmation import confirmed_redirect, consume_confirmation
from .trade_forms import ExplicitCheck, choices, count, text
from .trade_logic import floor_checks, require, state


class Layout(forms.Form):
    target = forms.ChoiceField(label="物料或交出工序")
    zone = forms.ChoiceField(label="指定分区", choices=[("", "按所选对象核对分区")] +
                             [(z, z) for z in ("原料区", "包材区", "半成品区", "成品区")])
    slot = text("固定位置（区内架号、层位或地面标线编号）")
    path_note = text("物料动线（起点、途经点、交接终点）")
    rule = text("本点适用的现场规范、通道及摆放要求")
    confirmed = forms.BooleanField(widget=ExplicitCheck,
        label="已核实本次定置和动线，可向本单报工人员展示，更新将保留旧记录")


class Verify(forms.Form):
    layout = forms.ChoiceField(label="核对定置点")
    observed_slot = text("现场实见位置（与固定位置逐字核对）")
    inspector = text("实际核对人或班组")
    tag = text("实物标识或批号")
    route_checked = forms.BooleanField(widget=ExplicitCheck,
        label="已按本点规范实查分区、位置、标识和通道，实际动线一致")


def location_key(value):
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def open_findings(issues, point):
    return [issue for issue, finding in issues.items()
            if finding["zone"] == "通道" or (finding["zone"] == point["zone"]
            and location_key(finding["place"]) == location_key(point["slot"]))]


def floor_board(snapshot, options):
    """Only owner-confirmed directions are shared. Never infer physical placement from stock."""
    groups = snapshot["groups"]
    targets = {}
    for code, row in snapshot["materials"].items():
        d = row.details
        if d.get("category") not in ("标准件", "选配件", "包装材料"):
            continue
        zone = "包材区" if d["category"] == "包装材料" else "原料区"
        targets[f"M:{row.pk}"] = dict(zone=zone, route=f'{d["item"]} · 物料 {code}')
    for key, plan in snapshot["plans"].items():
        targets[f"P:{key}"] = dict(zone="半成品区" if plan.handoff else "成品区",
                                   route=options[key]["route"], successor=plan.handoff_key)
    current = {r.details["target"]: r for r in groups["floor_layout"]}
    checks = {r.details["layout"]: r for r in groups["floor_verify"]}
    issues = {k: c["original"] for k, c in floor_checks(groups).items() if c["status"] in ("待整改", "待复查")}
    active = {}
    for key, layout in current.items():
        d = layout.details
        if key not in targets or any(d.get(k) != v for k, v in targets[key].items()):
            continue
        layout.blocks = open_findings(issues, d)
        layout.last_check = checks.get(str(layout.pk))
        active[key] = layout
    return targets, current, active, issues


def require_clear(issues, point):
    require(not open_findings(issues, point), "该位置或通道有巡检事项待整改或待复查，请先核实现场并处理。")


def require_layout(layout):
    require(layout, "工序或定置已变更，请先核对当前动线。")


class Move(forms.Form):
    plan = forms.ChoiceField(label="交出工序与未交合格数")
    units = count("本次交出件数")
    zone = choices("暂存区", "半成品区 工位交接区 待检区 成品区")
    slot = text("实际位置，如架号和层号")
    sender = text("实际交出人或班组")
    tag = text("实物标识、批号或交接单号")
    route_checked = forms.BooleanField(required=False, widget=ExplicitCheck,
        label="已设置定置点时必选：已现场核对实物标识、位置、动线及通道要求")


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
    targets, configured, active, issues = floor_board(snapshot, options)
    if kind == "floor_layout":
        if limited:
            raise PermissionDenied
        key = data["target"]
        target = targets.get(key)
        require(target and data["zone"] == target["zone"], "请按当前物料类别或工序终点选择指定分区。")
        require(not any(key == "P:" + d["plan"] for d in pending.values()), "该工序还有待接收批次，请先核清交接。")
        require(location_key(data["slot"]) not in ("通道", "过道", "消防通道"), "请填写定置点，不能指定通道。")
        require(not any(k != key and d.details["zone"] == data["zone"] and
                        location_key(d.details["slot"]) == location_key(data["slot"])
                        for k, d in active.items()), "本单该分区位置已有其他定置，请细分到架位。")
        data = dict(data, **target)
    elif kind == "floor_verify":
        layout = next((row for row in active.values() if str(row.pk) == data["layout"]), None)
        require_layout(layout)
        require_clear(issues, layout.details)
        require(data["observed_slot"] == layout.details["slot"], "实见位置与定置不符，请登记现场巡检。")
        data = dict(data, zone=layout.details["zone"], route=layout.details["route"])
    elif kind == "floor_move":
        source = options.get(data["plan"])
        require(source and data["units"] <= source["left"], "交出数超过本工序未交的合格件数。")
        require(not any(d["tag"] == data["tag"] and (not r or r["decision"] == "接收")
                        for _, d, r in history if d["plan"] == data["plan"]),
                "同工序已交过这个标识的货，请核对批次。")
        key = "P:" + data["plan"]
        require_clear(issues, data)
        require(not (snapshot["plans"][data["plan"]].handoff and data["zone"] == "成品区"),
                "本工序还有后道工序，不能直接交至成品区。")
        if key in configured:
            layout = active.get(key)
            require_layout(layout)
            require(data["zone"] == layout.details["zone"] and data["slot"] == layout.details["slot"],
                    "请按本工序指定分区和固定位置交接。")
            require(data["route_checked"], "交出前请实查位置、动线和通道并确认。")
            data["layout"] = str(layout.pk)
        else:
            data.pop("route_checked", None)
        data = dict(data, route=source["route"])
    else:
        shipment = pending.get(data["movement"])
        require(shipment, "这一批已处理，请刷新。")
        if data["decision"] == "接收":
            require_clear(issues, shipment)
        if shipment.get("layout") and data["decision"] == "接收":
            layout = active.get("P:" + shipment["plan"])
            require_layout(layout)
            require(str(layout.pk) == shipment["layout"], "请先核对交出时的定置版本。")
        require(data["decision"] == "退回" or data["checked"] == shipment["units"],
                "点数不符，请重新核对。整批退回后才能按实物重新交接。")
    TradeStep.objects.create(order=current, actor=request.user, kind=kind, details=data)
    current.revision += 1
    current.save(update_fields=["revision","updated"])


def floor(request, order, limited):
    s = state(order)
    options, pending, history = handovers(s)
    targets, configured, active, issues = floor_board(s, options)
    action = request.POST.get("action")
    layout = Layout(request.POST if action == "floor_layout" else None, auto_id="layout_%s")
    layout.fields["target"].choices = [("", "请选择")] + [
        (k, f'{d["zone"]} · {d["route"]} · #{k}') for k, d in targets.items()]
    verify = Verify(request.POST if action == "floor_verify" else None, auto_id="verify_%s")
    verify.fields["layout"].choices = [("", "请核对在用版本")] + [
        (str(r.pk), f'#{r.pk} · {r.details["zone"]} · {r.details["route"]}') for r in active.values()]
    forms_by_action = {"floor_verify": verify}
    if not limited:
        forms_by_action["floor_layout"] = layout
    move = Move(request.POST if action == "floor_move" else None)
    receive = Receive(request.POST if action == "floor_receipt" else None)
    move.fields["plan"].choices = [("", "请选择工序")] + [
        (k, f'{v["route"]} · 未交 {v["left"]} 件') for k, v in options.items() if v["left"] > 0]
    receive.fields["movement"].choices = [("", "请选择批次")] + [
        (k, f'#{k} · {v["tag"]} · {v["route"]} · {v["units"]} 件') for k,v in pending.items()]
    if request.method == "POST":
        forms_by_action.update(floor_move=move, floor_receipt=receive)
        if action not in forms_by_action or s["released"]:
            raise PermissionDenied
        form = forms_by_action[action]
        if any(len(request.POST.getlist(k)) > 1 for k in form.fields):
            raise PermissionDenied
        if form.is_valid():
            try:
                record(request, order, limited, action, form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                url = f"{request.path}?order={order.pk}&tab=report&floor=1&saved=1"
                revision = int(request.POST["revision"]) + 1
                return confirmed_redirect(request, f"{url}&save_revision={revision}", key="trade_floor")
        # A rejected write never carries a confirmation into a new revision.
        form.data = form.data.copy()
        for key in ("confirmed", "route_checked"):
            form.data.pop(key, None)
    saved = (consume_confirmation(request, key="trade_floor")
             and request.GET.get("save_revision") == str(order.revision))
    return render(request, "enterprise_portal/trade_floor.html", dict(
        limited=limited, layout=layout, verify=verify, points=active.values(), issues=issues,
        outdated=[r for k, r in configured.items() if k not in active],
        versions=reversed(s["groups"]["floor_layout"]), sightings=reversed(s["groups"]["floor_verify"]),
        order=order, saved=saved, move=move, receive=receive, history=history[::-1], pending=len(pending), released=s["released"]))
