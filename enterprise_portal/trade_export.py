"""Order-specific export facts. These records never advance shipment or authorize a release."""
from datetime import date

from django import forms
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from .models import OrderAttachment, TradeOrder, TradeStep
from .policy import can_view_business_workflows
from .trade_forms import date as date_field

# The four existing ship stages are authoritative for progress. Capture separate facts
# without inserting extra "ship" rows into the sequence used by payment and release.
EVENTS = {
    "so": ("取得 SO 订舱单", "已订舱"),
    "loaded": ("实际装船", "已报关"),
    "bill": ("取得海运提单（B/L）", "已出运"),
}


def _day(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


class History:
    def __init__(self, groups):
        self.stages = {row.details["stage"]: row for row in groups["ship"]}
        self.latest, self.open = {}, {}
        self.rows = groups["export_event"]
        for row in self.rows:
            event = row.details["event"]
            if event == "issue":
                self.open[row.pk] = row
            elif event == "resolve":
                self.open.pop(row.details["source_step"], None)
            elif event in EVENTS:
                self.latest[event] = row

    def choices(self):
        yield "", "请选择要登记的事项"
        for event, (title, stage) in EVENTS.items():
            if stage not in self.stages:
                continue
            previous = self.latest.get(event)
            if previous:
                yield f"{event}:{previous.pk}", f"更正 · {title}（原记录 #{previous.pk}）"
            else:
                yield event, title
        yield "issue", "登记履约异常"
        for pk, row in self.open.items():
            yield f"resolve:{pk}", f"登记异常处理结果 · #{pk} {row.details['reference']}"


class EventForm(forms.Form):
    entry = forms.ChoiceField(label="履约事项")
    day = date_field("实际发生日期", show_bounds=True)
    reference = forms.CharField(label="单号或关联凭据编号", max_length=150)
    note = forms.CharField(label="来源与核对依据、更正原因或异常处理说明", max_length=800,
                           widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, history, data=None):
        super().__init__(data, prefix="export")
        self.history = history
        self.fields["entry"].choices = list(history.choices())

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        event, _, target = data["entry"].partition(":")
        when = data["day"]
        if when > timezone.localdate():
            raise forms.ValidationError("实际发生日期不能晚于今天，预计时间请填在船期安排中。")
        history = self.history
        previous = history.latest.get(event)
        if event in EVENTS:
            label, stage = EVENTS[event]
            source = history.stages[stage]
            earliest = _day(source.details.get("day"))
            if not earliest or when < earliest:
                raise forms.ValidationError(f"请核对“{stage}”记录，{label}的日期不能早于该记录。")
            # Loading can precede sailing. The actual date of receiving a B/L can differ
            # from the date a copy was delivered. Show conflicts without rewriting either.
            departure = history.stages.get("已出运")
            if event in ("so", "loaded") and departure:
                sailed = _day(departure.details.get("day"))
                if not sailed or when > sailed:
                    raise forms.ValidationError("请核对实际出运日，订舱单和装船日期不能晚于出运日。")
            if event == "loaded" and "so" in history.latest and when.isoformat() < history.latest["so"].details["day"]:
                raise forms.ValidationError("装船日期早于已登记的订舱单日期，请核对。")
            if event == "so" and "loaded" in history.latest and when.isoformat() > history.latest["loaded"].details["day"]:
                raise forms.ValidationError("订舱单日期晚于已登记的装船日期，请核对。")
        elif event == "resolve":
            label, source = "登记异常处理结果", history.open[int(target)]
            if when.isoformat() < source.details["day"]:
                raise forms.ValidationError("处理日期不能早于异常登记的发生日期。")
        else:
            label, source = "登记履约异常", None
            if any(row.details["day"] == when.isoformat() and row.details["reference"] == data["reference"]
                   and row.details["note"] == data["note"] for row in history.open.values()):
                raise forms.ValidationError("该异常已登记，请核对待处理记录。")
        self.details = dict(event=event, label=label, day=when.isoformat(),
                            reference=data["reference"], note=data["note"])
        if source:
            self.details["source_step"] = source.pk
        if previous:
            if all(previous.details.get(k) == v for k, v in self.details.items()):
                raise forms.ValidationError("内容与上次相同，无需重复登记。")
            self.details["replaces"] = previous.pk
        return data


@transaction.atomic
def record(request, order):
    post = request.POST
    allowed = {"csrfmiddlewaretoken", "export_order", "revision", "action"}
    allowed.update("export-" + name for name in EventForm.base_fields)
    if (request.FILES or set(post) - allowed or any(len(values) != 1 for _, values in post.lists())
            or post.get("export_order") != str(order.pk)
            or request.GET.getlist("order") != [str(order.pk)] or request.GET.getlist("tab") != ["ship"]):
        raise PermissionDenied
    current = TradeOrder.objects.select_for_update().get(pk=order.pk)
    if current.owner_id != request.user.pk or not can_view_business_workflows(request.user):
        raise PermissionDenied
    groups = {kind: [] for kind in ("ship", "export_event")}
    for row in current.steps.filter(kind__in=groups.keys()):
        groups[row.kind].append(row)
    form = EventForm(History(groups), post)
    if current.revision != order.revision or post.get("revision") != str(current.revision):
        form.add_error(None, "本单已更新，本次未保存。请重新打开履约进度，核对原记录后再填。")
        return form
    if not form.is_valid():
        return form
    TradeStep.objects.create(order=current, actor=request.user, kind="export_event", details=form.details)
    current.revision += 1
    current.save(update_fields=["revision", "updated"])


def _originals(order, groups):
    candidates = [row for row in groups["attachment"] if row.actor_id == order.owner_id]
    if not candidates:
        return {}
    available = set(OrderAttachment.objects.filter(step__order=order, step__actor_id=order.owner_id)
                    .exclude(content=b"").values_list("step_id", flat=True))
    by_key = {}
    for row in reversed(candidates):
        d = row.details
        key = (d.get("category"), d.get("reference"))
        by_key.setdefault(key, []).append(dict(pk=row.pk, edition=d.get("edition"), available=row.pk in available,
                                             declaration=d.get("declaration_step")))
    return by_key


def panel(order, snapshot, context):
    groups = snapshot["groups"]
    history = History(groups)
    stages, current = history.stages, history.latest
    originals = _originals(order, groups)
    # Use the same localized, latest hand-off revision as the existing transport history.
    transport = context["transport_history"][-1][1] if context.get("transport_history") else {}
    nodes, warnings = [], []

    def add(title, row=None, category=None, *, day=None, ref=None, note=None, missing="未登记"):
        data = row.details if row else {}
        ref = ref if ref is not None else data.get("reference", data.get("ref"))
        docs = originals.get((category, ref), []) if category and ref else []
        if category == "报关单":
            docs = [doc for doc in docs if doc["declaration"] == row.pk]
        nodes.append(dict(title=title, pk=row.pk if row else None, when=day or data.get("day"),
                          reference=ref, note=note or data.get("note"), docs=docs, missing=missing))

    booking, customs, sailed, copy = (stages.get(k) for k in ("已订舱","已报关","已出运","已交提单副本"))
    so, loaded, bill = (current.get(k) for k in EVENTS)
    add("订舱", booking)
    add("SO 订舱单", so, "订舱单", missing="尚未登记取得订舱单")
    handoff = groups["transport"][-1] if transport else None
    truck = " · ".join(v for v in (transport.get("truck"), transport.get("warehouse")) if v)
    add("拖车与指定仓库", handoff if truck else None, note=truck)
    add("实际进仓", handoff if transport.get("gate_in") else None, "进仓凭据",
        day=transport.get("gate_in"), ref=transport.get("gate_ticket"))
    weight = transport.get("weight_kg")
    add("实际过磅", handoff if transport.get("weighed") else None, "磅单",
        day=transport.get("weighed"), ref=transport.get("weight_ticket"), note=f"{weight} kg" if weight else "")
    add("出口报关", customs, "报关单")
    add("实际装船", loaded, "装船凭据")
    add("实际出运", sailed)
    add("海运提单（B/L）", bill, "提单", missing="尚未登记取得提单")
    # A later acquisition correction cannot relabel the historical copy or its originals.
    same_ref = copy and bill and copy.details.get("ref") == bill.details["reference"]
    add("已交提单副本" if copy else "交提单副本", copy, None if same_ref else "提单", missing="尚未登记交副本")
    if snapshot["copy_issue"]:
        warnings.append("本单交副本记录待核对，请核实提单号、交付日期和实际出运记录。")
    if so and booking and so.details["reference"] != booking.details.get("ref"):
        warnings.append("订舱单号与订舱登记编号不同，请对照货代凭据。")
    if customs:
        for label, key in (("进仓", "gate_in"), ("过磅", "weighed")):
            value = transport.get(key)
            if not value or value == "待核对":
                warnings.append(f"已报关，实际{label}时间待核对。")
            elif value[:10] > customs.details["day"]:
                warnings.append(f"实际{label}晚于报关日，请核对顺序。")
    if sailed and not loaded:
        warnings.append("已登记出运，尚无实际装船记录。")
    if sailed and loaded and loaded.details["day"] > sailed.details["day"]:
        warnings.append("装船日期晚于已登记的出运日，请核对原记录。")
    if copy and not bill:
        warnings.append("已有交副本记录，仍需单独核对取得提单的日期与单号。")
    if copy and bill and not same_ref:
        warnings.append("取得的提单号与交副本记录不一致，请分别核对。")
    if copy and bill and (copy.details.get("day") or "") < bill.details["day"]:
        warnings.append("交副本日期早于取得提单的登记日期，请核对。")
    latest_quality = {r.details["item"]: r for r in groups["quality"]}
    operations = {}
    for plan in snapshot["plans"].values():
        operations.setdefault(plan.details["item"], []).append(plan.left == 0)
    quality = []
    for code, item in snapshot["items"].items():
        done = operations.get(code, [])
        quality.append((code, sum(done), len(done), latest_quality.get(code), item.pending))
    context.update(export_form=EventForm(history), export_nodes=nodes, export_quality=quality,
                   export_open=list(history.open.values()), export_history=history.rows, export_warnings=warnings)
