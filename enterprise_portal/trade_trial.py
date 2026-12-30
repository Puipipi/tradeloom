"""Separate a small trial's measured waste from order quantities and cost assumptions."""
from decimal import Decimal
from fractions import Fraction

from django import forms
from django.core.exceptions import ValidationError
from django.db.models import Exists, OuterRef, Q

from .models import OwnerSupplierReply, RetailObservation
from .trade_market_annual import AnnualSample, annual_groups
from .trade_market_sample import _percent
from .retail_observations import KEY, MISSING, compare, key_for, missing_basis, series_break
from .trade_forms import CURRENCIES


class WorkshopForm(AnnualSample):
    """Owner-reviewed design references, never an order change or a workshop result."""
    work_base = forms.ChoiceField(label="本单对照款")
    work_reply = forms.ChoiceField(label="本人登记的供应商新品回复")
    work_feature = forms.CharField(label="新品特征（摘自回复规格或原始凭据，勿填价格、客户或联系方式）",
                                   min_length=2, max_length=40)
    work_currency = forms.ChoiceField(label="观察币种", choices=[("", "请选择")] + [(c,c) for c in CURRENCIES])
    work_axis = forms.ChoiceField(label="本次只试一个方向", choices=[(k,k) for k in ("颜色","图案","风格")])
    work_value = forms.CharField(label="所选币种最近一年样本中的领先取值（并列时选一项）", max_length=40)
    work_machine = forms.DecimalField(label="设备可用宽度（毫米）", required=False, min_value=Decimal("0.001"),
                                      max_digits=8, decimal_places=3)
    work_trim = forms.DecimalField(label="两侧合计裁边预留（毫米，无预留填 0）", required=False,
                                   min_value=0, max_digits=8, decimal_places=3)
    work_route = forms.CharField(label="拟试工序（按顺序每行一道）", required=False, max_length=320,
                                 widget=forms.Textarea(attrs={"rows":3}))
    work_finish = forms.CharField(label="后道拟验证的做法及判定点", required=False, max_length=160)
    work_review = forms.BooleanField(label="已核对新品特征、使用范围、目标市场和原款，仅生成独立试样设想，不采纳报价或代替试制。")

    def __init__(self, order, items, replies, data):
        super().__init__(data)
        self.order = order
        self.bases = {str(row.pk): row for row in items.values()}
        self.replies = {str(row.pk): row for row in replies}
        self.fields["work_base"].choices = [("", "请选择")] + [
            (key, f"{row.details['item']} · {row.details.get('name','')}") for key,row in self.bases.items()]
        self.fields["work_reply"].choices = [("", "请选择")] + [
            (key, " · ".join(str(row.terms.get(k,"")) for k in ("supplier","reference","specification")))
            for key,row in self.replies.items()]

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        if self.data.get("work_review") != "on":
            raise ValidationError("请先复核新品特征与使用范围。")
        if self.order.market and self.order.market.strip().casefold() != data["annual_market"].casefold():
            raise ValidationError("请核对本单市场和年度样本市场。")
        reply = self.replies[data["work_reply"]]
        feature = data["work_feature"]
        if feature.casefold() in MISSING or not any(feature in reply.terms.get(k,"") for k in ("specification","source")):
            raise ValidationError("请从所选供应商回复中核对新品特征，不能自行补写。")
        group = next((g for g in annual_groups(data["annual_rows"]) if g["currency"] == data["work_currency"]), None)
        if not group or group.get("reason"):
            raise ValidationError("所选币种最近一年缺少完整正销量，不能形成试样依据。")
        dimension = next(d for d in group["dimensions"] if d["title"] == data["work_axis"])
        selected = next((r for r in dimension.get("rows", []) if r.get("leader") and r["label"] == data["work_value"]), None)
        if not selected:
            raise ValidationError("请核对年度样本，须有两种以上完整取值并选择其中一个销量领先项。")
        data.update(base=self.bases[data["work_base"]], reply=reply, group=group, selected=selected)
        return data


def _workshop(request, order, items, ctx, submit):
    from .email_login import is_verified_enterprise_session
    from .policy import capability_policy, is_enterprise_owner
    from .supplier_checks import offer_block

    if not (is_verified_enterprise_session(request) and is_enterprise_owner(request.user)
            and capability_policy(request.user)["quotation_data"]):
        if submit:
            ctx["idea_error"] = "当前无法复核供应商依据。"
        return
    replies = OwnerSupplierReply.objects.filter(owner=request.user, sourcing__owner=request.user).order_by("-created_at","-pk")[:30]
    usable = [row for row in replies if row.terms.get("valid_until") and not offer_block(row.terms,order.due)]
    form = ctx["workshop_form"] = WorkshopForm(order, items, usable, request.POST if submit else None)
    if not submit:
        return
    allowed = set(form.fields) | {"action", "idea_mode", "revision", "csrfmiddlewaretoken"}
    if (request.POST.getlist("revision") != [str(order.revision)] or request.POST.getlist("idea_mode") != ["workshop"]
            or request.FILES or set(request.POST) - allowed or any(len(v) != 1 for _,v in request.POST.lists())):
        ctx["idea_error"] = "本单已更新或选择不唯一，请重新核对。"
        return
    if not form.is_valid():
        return
    data = form.cleaned_data
    base, group, selected = data["base"], data["group"], data["selected"]
    axis, value = data["work_axis"], selected["label"]
    idea = {
        "颜色": f"仅在单侧加一条{value}细边，另一侧保留底色，检查色差和对位。",
        "图案": f"将{value}拆为疏密交替的小单元，比较接版处是否断纹。",
        "风格": f"以{value}为方向，只调整边饰的留白比例，比较折叠后的辨识度。",
    }[axis]
    route = [s.strip() for s in data["work_route"].splitlines() if s.strip()]
    # Labels are compared verbatim. A different label calls for review, not a capability verdict.
    prior = base.details.get("finishes") or []
    unconfirmed = list(dict.fromkeys(step for step in route if step not in prior))
    result = ctx["workshop"] = dict(data=data, idea=idea, route=route, transfers=max(0, len(route)-1),
                                    unconfirmed=unconfirmed)
    width, trim, machine = base.details.get("width_mm"), data["work_trim"], data["work_machine"]
    if width and trim is not None and Decimal(str(width)) > 0:
        width = Decimal(str(width))
        required = width + trim
        result.update(required=required, trim_rate=_percent(Fraction(trim)/Fraction(width)))
        if machine is not None:
            result["fits"] = required <= machine
            if not result["fits"]:
                return
    note = (f"待试做，原款#{base.pk}，供应商回复#{data['reply'].pk}，"
            f"{group['year']}年{group['currency']}样本{axis}：{value}。{idea}")
    cited = f"{note} 年度依据：{data['annual_source']}"
    if len(cited) <= 180:
        note = cited
    if len(note) <= 180:
        ctx["proposal"] = dict(workshop=True, note=note)
    else:
        result["long_note"] = True


def sample_proposal(request, order, items, ctx):
    """Preview one controlled variation. Neither market data nor a design is a trial result."""
    post = request.method == "POST"
    params = request.POST if post else request.GET
    term = ctx["idea_query"] = params.get("idea_q", "").strip()[:120]
    if "\x00" in term or len(params.getlist("idea_q")) > 1:
        ctx["idea_query"] = ""
        ctx["idea_error"] = "请重新输入查找条件。"
        return
    workshop = post and ("idea_mode" in params or any(k.startswith(("work_", "annual_")) for k in params))
    if not post or workshop:
        _workshop(request, order, items, ctx, workshop)
        if workshop:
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
