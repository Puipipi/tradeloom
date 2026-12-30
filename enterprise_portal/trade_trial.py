"""Separate a small trial's measured waste from order quantities and cost assumptions."""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q

from .models import RetailObservation
from .retail_observations import KEY, MISSING, compare, key_for, missing_basis, series_break
from .trade_forms import CURRENCIES


def sample_proposal(request, order, items, ctx):
    """Preview one controlled variation. Neither market data nor a design is a trial result."""
    post = request.method == "POST"
    params = request.POST if post else request.GET
    term = ctx["idea_query"] = params.get("idea_q", "").strip()[:120]
    if "\x00" in term or len(params.getlist("idea_q")) > 1:
        ctx["idea_query"] = ""
        ctx["idea_error"] = "请重新输入查找条件。"
        return
    records = RetailObservation.objects.filter(owner=request.user, day__lte=ctx["today"])
    newer = records.filter(day__gt=OuterRef("day"), **{k: OuterRef(k) for k in KEY})
    latest = records.filter(~Exists(newer))
    if term:
        latest = latest.filter(Q(item__icontains=term) | Q(spec__icontains=term) |
                               Q(market__icontains=term) | Q(store__icontains=term))
    rows = ctx["idea_choices"] = list(latest.order_by("-day", "-pk")[:30])
    if not post:
        return
    if params.get("revision") != str(order.revision):
        ctx["idea_error"] = "本单已更新，请按最新款式重新选择。"
        return
    chosen_base, chosen_market = params.getlist("base_design"), params.getlist("observation")
    base = next((r for r in items.values() if chosen_base == [str(r.pk)]), None)
    current = next((r for r in rows if chosen_market == [str(r.pk)]), None)
    if not base or not current:
        ctx["idea_error"] = "请重新选择本单当前款式和最新卖场记录。"
        return

    def usable(row):
        return (row.price > 0 and row.amount > 0 and row.currency in CURRENCIES
                and not missing_basis(row.store, row.unit)
                and all(v.strip().casefold() not in MISSING for v in (row.market, row.item, row.spec, row.source)))

    if not usable(current):
        ctx["idea_error"] = "卖场记录的商品、价格、规格、比较单位或来源待核实，请先补齐依据。"
        return
    previous = records.filter(**key_for(current), day__lt=current.day).order_by("-day").first()
    evidence = [current]
    if previous and usable(previous):
        evidence.append(previous)
    compare(evidence)
    movement = ""
    if len(evidence) == 2 and not series_break(current, previous.day, previous.amount):
        movement = "上升" if current.rate > previous.rate else "下降" if current.rate < previous.rate else "持平"
    details = base.details
    missing = [label for key, label in (("fabric", "底布"), ("width_mm", "带宽（毫米）"),
                                        ("color", "色号"), ("finishes", "工艺"))
               if not details.get(key)]
    if current.unit == "卷" and current.amount > 1 and current.amount == int(current.amount):
        idea = f"配色组样。参照每组 {int(current.amount)} 卷的包装，保持底布和带宽，只把其中一卷改成对比色，先用色样对照原款。"
    else:
        idea = "撞色边样。保持底布和带宽，在原款单侧试一条对比色细边，对照所选卖场规格检查辨识度和边缘效果。"
    citation = "、".join(f"#{r.pk}（{r.day}）" for r in evidence)
    note = f"试样设想，待验证。原款记录 #{base.pk}，卖场记录 {citation}。{idea}"
    ctx["proposal"] = dict(base=base, evidence=evidence, movement=movement, idea=idea, missing=missing, note=note)


def _extra_label(extra, allowance):
    """Do not display equality or zero when rounding would hide a measured difference."""
    for places in (2, 6):
        label = f"{extra:.{places}f}"
        rounded = Decimal(label)
        if (rounded == extra or rounded and
                (rounded > allowance and extra > allowance or rounded < allowance and extra < allowance)):
            return label + "%"
    if not rounded:
        return "不足 0.000001%"
    return ("高于 " if extra > rounded else "低于 ") + label + "%"


def record_trial(data, snapshot):
    item = snapshot["items"][data["item"]]
    if snapshot["groups"]["plan"] or snapshot["groups"]["stock"]:
        raise ValidationError("已经收料或排产，不能补录投产前试制。")
    used = data["input_qty"] - data["leftover"]
    if used <= 0:
        raise ValidationError("可回用余料必须小于本次领料。")
    if data["passed"] > data["tested"]:
        raise ValidationError("通过后道的件数不能超过试做件数。")
    if not data["passed"] and data["downstream"]=="通过":
        raise ValidationError("没有合格件，后道加工结果不能选择通过。")
    reasons = []
    if data["passed"] < data["tested"]:
        reasons.append("后道有未通过件，请复查失败原因")
    if data["downstream"] != "通过":
        reasons.append("后道工艺仍待验证")
    if not data["passed"]:
        reading = "无合格品，不能估算单件耗用"
    else:
        standard = data["net"] * data["passed"]
        if standard > used:
            raise ValidationError("合格品净用量大于扣除余料后的领料量，请核对单位和件数。")
        delta = used - standard
        extra = delta * 100 / standard
        data.update(extra=format(extra, ".6f"), per_good=format(used/data["passed"], ".6f"))
        reading = f"合格品平均用料 {data['per_good']} {data['unit']}，比标准另耗 {_extra_label(extra, data['allowance'])}"
        if delta * 100 > standard * data["allowance"]:
            reasons.append("另耗超过本次设定，请复核工艺或报价预留")
    data.update(design_id=item.pk, excess=bool(reasons),
                result=f"通过 {data['passed']}/{data['tested']} 件，{reading}。"+
                ("，".join(reasons) if reasons else "本次样件达到所填条件，仍需确认封样和量产能力"))


def trial_rows(snapshot):
    latest = {}
    for row in snapshot["groups"]["trial"]:
        latest[row.details["item"]] = row
    for code, row in latest.items():
        design = snapshot["items"][code]
        status = []
        if row.details["design_id"] != design.pk:
            status.append("款式已改版，请重新试做")
        if code not in snapshot["proofs"] or code in snapshot["proof_pending"]:
            status.append("待确认封样")
        if code in snapshot["unchecked"]:
            status.append("待核对特殊工艺承接能力和价格")
        yield code,row.details,status
