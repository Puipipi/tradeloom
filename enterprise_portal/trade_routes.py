"""Reusable production methods. Never transfer customer, staff, price or delivery data."""
from django import forms
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404

from .models import TradeOrder, TradeStep
from .trade_logic import require, state


EXAMPLES = {
    "roll": ("线轴打卷", ("粘纸管", "卷带", "贴美纹胶纸", "装胶袋贴标", "装箱封箱")),
    "bow": ("蝴蝶结 · 机器结", ("机器结", "整形", "装袋贴标", "装箱封箱")),
    "hand": ("蝴蝶结 · 手结", ("手结蝴蝶结", "整形", "装袋贴标", "装箱封箱")),
    "pail": ("桶装组合", ("制桶", "组合核对", "装桶", "装箱封箱")),
}


class SaveRoute(forms.Form):
    style = forms.ChoiceField(label="模板来源款号")
    shape = forms.ChoiceField(label="成品形态", choices=[("", "请选择")] +
        [(label, label) for label, _ in EXAMPLES.values()] + [("其他", "其他")])
    title = forms.CharField(label="模板名（建议注明规格）", max_length=80)

    def __init__(self, snapshot, data):
        super().__init__(data)
        keys = {plan.details["item"] for plan in snapshot["plans"].values()}
        self.fields["style"].choices = [("", "请选择款号")] + [(k, k) for k in sorted(keys)]


def capture(snapshot, style):
    measurements = {row.details["process"]: row.details for row in snapshot["groups"]["labor"]
                    if row.details["item"] == style}
    steps = [r.details for r in snapshot["plans"].values() if r.details["item"] == style]
    result = []
    for step in sorted(steps, key=lambda d: int(d["sequence"])):
        data = {k:step[k] for k in ("sequence", "process", "station", "machines", "workers", "rate")}
        measurement = measurements.get(step["process"])
        if measurement:
            data.update({k:measurement[k] for k in ("seconds", "pieces", "factor")})
        result.append(data)
    require(result, "请先为来源款式排工序。")
    return result


@transaction.atomic
def save_route(user, order, revision, data):
    current = get_object_or_404(TradeOrder.objects.select_for_update(), owner=user, pk=order.pk)
    require(str(current.revision) == revision, "工序或工时有更新，请刷新后核对。")
    route = dict(data, operations=capture(state(current), data["style"]))
    entry = TradeStep.objects.create(order=current, actor=user, kind="route_template", details=route)
    current.revision += 1
    current.save(update_fields=["revision", "updated"])
    return entry.pk


def select_route(user, query, tab, initial, ctx):
    templates = TradeStep.objects.filter(order__owner=user, kind="route_template")
    ctx["example_routes"] = [(k, label) for k, (label, _) in EXAMPLES.items()]
    key = query.get("route")
    if key or query.get("routes") == "1":
        ctx["my_routes"] = templates.order_by("-pk").values_list("pk", "details__shape", "details__title")
    if not key:
        return
    if key in EXAMPLES:
        label, names = EXAMPLES[key]
        ops = [dict(sequence=i, process=name) for i,name in enumerate(names,1)]
        ctx["route_label"] = label + " · 示例，请按工厂实际情况修改"
    elif key.isascii() and key.isdecimal() and len(key) <= 18:
        saved = get_object_or_404(templates, pk=key).details
        ops = saved["operations"]
        ctx["route_label"] = saved["shape"] + " · " + saved["title"]
    else:
        raise Http404
    ctx.update(route_key=key, route_ops=ops)
    if "operation" in query:
        position = query["operation"]
        if not position.isascii() or not position.isdecimal() or len(position)>3 or not 1 <= int(position) <= len(ops):
            raise Http404
        # A local labor copy includes its own rate. Replacing only the operation or
        # timings would silently price a different process at that copied rate.
        if tab == "labor" and query.get("copy") and initial.get("process"):
            ctx["warning"] = "已保留本单复制的工时和工价，未叠加工艺路线。要改用模板，请单独选择一道工序。"
            return
        row = ops[int(position)-1]
        fields = (("process", "sequence", "station", "machines", "workers", "rate") if tab=="plan" else
                  ("process", "seconds", "pieces", "factor"))
        initial.update({k: row[k] for k in fields if k in row})
        ctx["operation"] = row["process"]
