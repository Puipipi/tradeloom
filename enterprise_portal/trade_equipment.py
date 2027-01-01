"""Per-owner workshop equipment. Orders and payroll are never modified here."""

import re
from datetime import timedelta
from unicodedata import normalize

from django import forms
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, F, OuterRef, Q
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .models import MachineOutage, MachineService, MachineSpare, TradeOrder, TradeStep, WorkshopMachine
from .trade_forms import date, moment, text
from .trade_logic import state


def stopped_stations(owner):
    result = {}
    for fault in MachineOutage.objects.filter(machine__owner=owner, resumed=None).order_by("code"):
        result.setdefault(fault.station.strip().casefold(), []).append(fault)
    return result


def affected_plans(owner, station, *, machine_id=None):
    # Keep the station-wide check for shared capacity. A specific unit may have moved since planning.
    scope = Q(details__station__iexact=station)
    if machine_id is not None:
        scope |= Q(details__machine_snapshot__id=machine_id)
    scheduled = TradeStep.objects.filter(scope, order__owner=owner, kind="plan").values("order_id")
    orders = (TradeOrder.objects.filter(owner=owner, pk__in=scheduled)
              .prefetch_related("steps").order_by("due", "number"))
    for order in orders.iterator(chunk_size=40):
        snapshot = state(order)
        if snapshot["released"] or snapshot["shipment"] in ("已出运", "已交提单副本"):
            continue
        for plan in snapshot["plans"].values():
            if plan.left <= 0:
                continue
            original = plan.details["station"]
            if original.strip().casefold() == station.strip().casefold():
                yield {"order": order, "plan": plan}
                continue
            saved = plan.details.get("machine_snapshot")
            if isinstance(saved, dict) and type(saved.get("id")) is int and saved["id"] == machine_id:
                yield {"order": order, "plan": plan, "original_station": original}


def _contingency(ctx, query, ongoing):
    # Re-read the current remainder on every request. A link for an old
    # breakdown must not silently refer to a subsequent one on the machine.
    row = next((item for item in ctx.get("affected", ())
                if query["draft"] == f'{ongoing.pk}.{item["plan"].pk}'), None)
    if not row:
        ctx["outage_error"] = "这份预案已失效，请核对设备状态和剩余工序。"
        return
    plan = row["plan"]
    quantity = int(query.get("quantity", plan.left))
    if quantity > plan.left:
        ctx["outage_error"] = "询价数量超过当前剩余件数，请按最新进度重新生成预案。"
        return
    ctx["selected_plan"] = row
    ctx["inquiry_qty"] = quantity
    ctx["draft_key"] = query["draft"]
    ctx["inquiry"] = (
        f'您好，想了解贵方能否承接「{plan.details["process"]}」加工，款号 {plan.details["item"]}，'
        f'暂按 {quantity} 件询价。\n'
        "请告知可接数量、最早交回时间、计价单位、含税单价、运费承担方式以及来料和样品要求。\n"
        "请先回复报价与交期，确认样品及验收要求后再另行下单。"
    )


def _process_key(value):
    # Exact names only. Preserve internal spaces, punctuation, numbers and qualifiers.
    return normalize("NFC", value.strip()).casefold()


def machine_choices(owner):
    rows = WorkshopMachine.objects.filter(owner=owner).order_by("station", "code")
    return [(f"{pk}.{revision}", f"{station} · {code} · {name}")
            for pk, revision, station, code, name in rows.values_list("pk", "revision", "station", "code", "name")]


def record_machine(order, details):
    """Resolve the validated choice again under the plan save transaction."""
    token = details.pop("machine", "")
    if not token:
        return
    pk, revision = token.split(".")
    machine = WorkshopMachine.objects.select_for_update().filter(owner_id=order.owner_id, pk=pk).first()
    if not machine or str(machine.revision) != revision:
        raise forms.ValidationError({"machine": "设备记录已更新，请重新选择并核对。"})
    if machine.station.strip().casefold() != details["station"].strip().casefold():
        raise forms.ValidationError({"machine": f"设备 {machine.code} 属于「{machine.station}」，请核对工位或设备组。"})
    process = details["process"]
    if len(process.splitlines()) != 1:
        raise forms.ValidationError({"process": "指定设备时请只填写一个工序名称。"})
    key = _process_key(process)
    if key in map(_process_key, machine.excluded_processes.splitlines()):
        raise forms.ValidationError({
            "machine": f"设备 {machine.code}（{machine.name}）已登记不支持工序「{process}」，请另选设备或核对设备保养记录。"
        })
    details["machine_snapshot"] = {
        "id": machine.pk, "revision": machine.revision, "code": machine.code, "name": machine.name,
        "fit": "supported" if key in map(_process_key, machine.supported_processes.splitlines()) else "unknown",
    }


class MachineForm(forms.ModelForm):
    supported_processes = text("已确认支持的工序（选填，每行一个完整名称，不区分大小写）", required=False, long=True)
    excluded_processes = text("明确不支持的工序（选填，每行一个完整名称，两栏都未列出的工序待核对）", required=False, long=True)
    next_service = date("下次保养日期")
    interval = forms.IntegerField(label="每隔多少天保养", min_value=1, max_value=3650)

    class Meta:
        model = WorkshopMachine
        fields = ("code", "name", "station", "keeper", "interval", "next_service",
                  "supported_processes", "excluded_processes")
        labels = {"code": "设备编号", "name": "设备名称", "station": "工位或设备组", "keeper": "负责人"}

    def clean(self):
        data = super().clean()
        seen = set()
        for field in ("supported_processes", "excluded_processes"):
            if field not in data:
                continue
            # An older maintenance form can omit both fields. An explicit blank clears the list.
            value = data[field] if field in self.data else self.initial.get(field, "")
            names = [line.strip() for line in value.splitlines() if line.strip()]
            for name in names:
                key = _process_key(name)
                if len(name) > 180:
                    self.add_error(field, "每个工序名称最多 180 个字符。")
                    break
                if key in seen:
                    self.add_error(field, f"工序「{name}」已登记，请勿重复或同时标为支持和不支持。")
                    break
                seen.add(key)
            else:
                data[field] = "\n".join(names)
        return data

    def clean_code(self):
        code = self.cleaned_data["code"].upper()
        if len(code) > 60:
            raise forms.ValidationError("编号不超过 60 个字符。")
        return code


class ServiceForm(forms.Form):
    day = date("实际保养日期", today=True)
    operator = text("实际保养人", size=100)
    note = text("做了哪些保养，检查结果如何", long=True)


class OutageForm(forms.Form):
    at = moment("停机时间")
    result = text("设备故障和受影响的工序", size=500)

    def __init__(self, data, *, resume):
        super().__init__(data)
        self.fields["at"].required = True
        if resume:
            self.fields["at"].label = "实际复工时间"
            self.fields["result"].label = "如何处理，谁确认恢复运行"

    def clean_at(self):
        value = self.cleaned_data["at"]
        if value.second or value.microsecond or value > timezone.now() or value.year < 2000:
            raise forms.ValidationError("请按分钟填写已经发生的时间。")
        return value


def _outage(machine, form, resume):
    when = form.cleaned_data["at"]
    open_record = machine.outages.filter(resumed=None).first()
    if resume:
        if not open_record or when <= open_record.started:
            form.add_error("at", "请先核对停机记录，复工时间必须晚于停机时间。")
            return
        open_record.resumed = when
        open_record.resolution = form.cleaned_data["result"]
        open_record.save(update_fields=["resumed", "resolution"])
    else:
        if open_record or machine.outages.filter(resumed__gt=when).exists():
            form.add_error("at", "已有停机记录，请先核对上次复工时间。")
            return
        machine.outages.create(started=when, station=machine.station, code=machine.code,
                               reason=form.cleaned_data["result"])
    machine.revision += 1
    machine.save(update_fields=["revision"])


class SpareForm(forms.ModelForm):
    count = forms.IntegerField(label="实盘数量", min_value=0, max_value=99999999)
    minimum = forms.IntegerField(label="最低留存量", min_value=0, max_value=99999999)

    class Meta:
        model = MachineSpare
        fields = ("name", "unit", "count", "minimum", "location")
        labels = {"name": "备件名称及规格", "unit": "单位", "location": "存放位置"}


def _save_spare(machine, part, form):
    candidates = machine.spares.filter(name__iexact=form.cleaned_data["name"])
    if part:
        candidates = candidates.exclude(pk=part.pk)
    if candidates.exists():
        form.add_error("name", "这台设备已有同名备件，请更新原记录或注明不同规格。")
        return
    if part:
        current = get_object_or_404(machine.spares, pk=part.pk)
        for field, value in form.cleaned_data.items():
            setattr(current, field, value)
        current.save()
    else:
        machine.spares.create(**form.cleaned_data)
    machine.revision += 1
    machine.save(update_fields=["revision"])


def _update(machine, form, action, today):
    if action == "service":
        data = form.cleaned_data
        last = machine.services.order_by("-day").values_list("day", flat=True).first()
        if data["day"] > today or (last and data["day"] <= last):
            form.add_error("day", "请填已完成的日期，并且晚于上次记录。同一天的保养请合并登记。")
            return
        due = data["day"] + timedelta(days=machine.interval)
        MachineService.objects.create(machine=machine, planned=machine.next_service, next_service=due, **data)
        machine.next_service = due
    else:
        if (any(getattr(machine, key) != form.cleaned_data[key] for key in ("code", "station"))
                and machine.outages.filter(resumed=None).exists()):
            form.add_error(None, "停机中不能更换工位或编号，请在复工后修改。")
            return
        last = machine.services.order_by("-day").values_list("day", flat=True).first()
        if last and form.cleaned_data["next_service"] <= last:
            form.add_error("next_service", "下次保养日期应晚于最近一次实际保养。")
            return
        for field, value in form.cleaned_data.items():
            setattr(machine, field, value)
    machine.revision += 1
    machine.save()


def equipment(request, ctx):
    query = request.GET
    writing = request.method == "POST"
    if (set(query) - {"report", "machine", "page", "spare", "events", "draft", "quantity"}
            or any(len(query.getlist(k)) != 1 for k in query)
            or any(k in query and not re.fullmatch(r"[1-9][0-9]{0,17}", query[k]) for k in ("machine", "spare"))
            or ("spare" in query and "machine" not in query)
            or ("draft" in query and ("machine" not in query or writing or "spare" in query
                                      or not re.fullmatch(r"[1-9][0-9]{0,18}[.][1-9][0-9]{0,18}", query["draft"])))
            or ("quantity" in query and ("draft" not in query or not re.fullmatch(r"[1-9][0-9]{0,17}", query["quantity"])))
            or (writing and any(len(request.POST.getlist(k)) != 1 for k in request.POST))):
        return HttpResponseBadRequest("请重新打开设备保养。")
    machines = WorkshopMachine.objects.filter(owner=request.user)
    machine = get_object_or_404(machines, pk=query["machine"]) if "machine" in query else None
    part = get_object_or_404(machine.spares, pk=query["spare"]) if "spare" in query else None
    action = request.POST.get("action") if writing else None
    allowed = {"edit", "service", "spare", "stop", "resume"} if machine else {"create"}
    if writing and action not in ({"spare"} if part else allowed):
        return HttpResponseBadRequest("请选择要操作的设备。")
    # Do not bind a ModelForm directly to the displayed record: an invalid edit
    # must not change the name, date or station in the header.
    initial = {key: getattr(machine, key) for key in MachineForm.base_fields} if machine else {}
    card = MachineForm(request.POST if action in ("create", "edit") else None, initial=initial)
    service = ServiceForm(request.POST if action == "service" else None)
    initial_part = {key: getattr(part, key) for key in SpareForm.base_fields} if part else {}
    spare = SpareForm(request.POST if action == "spare" else None, initial=initial_part, auto_id="spare_%s")
    ongoing = machine.outages.filter(resumed=None).first() if machine else None
    outage = OutageForm(request.POST if action in ("stop", "resume") else None, resume=bool(ongoing))
    active = {"service": service, "spare": spare, "stop": outage, "resume": outage}.get(action, card)
    if writing and active.is_valid():
        try:
            with transaction.atomic():
                if machine:
                    current = get_object_or_404(machines.select_for_update(), pk=machine.pk)
                    if request.POST.get("revision") != str(current.revision):
                        active.add_error(None, "设备记录已更新，请重新打开后核对。")
                    elif action == "spare":
                        _save_spare(current, part, spare)
                    elif action in ("stop", "resume"):
                        _outage(current, outage, action == "resume")
                    else:
                        _update(current, active, action, ctx["today"])
                else:
                    current = WorkshopMachine.objects.create(owner=request.user, **card.cleaned_data)
                if not active.errors:
                    anchor = "#spares" if action == "spare" else ""
                    return redirect(f"{request.path}?report=equipment&machine={current.pk}{anchor}")
        except IntegrityError:
            if action not in ("edit", "create") or not machines.filter(code=card.cleaned_data["code"]).exists():
                raise
            card.add_error("code", "已有这个设备编号，请打开已有设备或更换编号。")
    ctx.update(title="设备保养", equipment_page=True, machine=machine, card=card, service=service)
    if machine:
        if ongoing:
            ctx["affected"] = list(affected_plans(request.user, ongoing.station, machine_id=ongoing.machine_id))
            ctx["alternatives"] = (machines.filter(station__iexact=ongoing.station)
                                   .exclude(pk__in=MachineOutage.objects.filter(
                                       machine__owner=request.user, resumed=None).values("machine_id"))
                                   .order_by("code"))
        if "draft" in query:
            _contingency(ctx, query, ongoing)
        if outage.errors and (action == "resume") != bool(ongoing):
            outage = OutageForm(None, resume=bool(ongoing))
            ctx["outage_error"] = "停机状态已变化，请核对当前状态后再登记。"
        ctx.update(ongoing=ongoing, outage=outage,
                   closed=Paginator(machine.outages.exclude(resumed=None).order_by("-started"), 10)
                   .get_page(query.get("events")))
        ctx["history"] = Paginator(machine.services.order_by("-day"), 20).get_page(query.get("page"))
        ctx.update(spare=spare, part_record=part,
                   spares=machine.spares.order_by((F("minimum") - F("count")).desc(), "name"))
    else:
        machines = machines.annotate(
            short_parts=Count("spares", filter=Q(spares__count__lt=F("spares__minimum"))),
            stopped=Exists(MachineOutage.objects.filter(machine_id=OuterRef("pk"), resumed=None)),
        )
        ctx["machines"] = Paginator(machines.order_by("-stopped", "next_service", "code"), 20).get_page(query.get("page"))
    return render(request, "enterprise_portal/trade.html", ctx)
