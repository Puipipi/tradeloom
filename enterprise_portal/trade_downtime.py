"""Actual lost team time per scheduled operation, kept out of wages and production totals."""
from datetime import timedelta
import re
from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import redirect, render
from django.utils import timezone

from .models import TradeStep
from .trade_floor import lock_for_work
from .trade_forms import moment, text
from .trade_logic import require, state


class Interval(forms.Form):
    plan=forms.ChoiceField(label="工序和工位")
    start=moment("停工开始")
    end=moment("实际复工")
    people=forms.IntegerField(label="受影响人数",min_value=1,max_value=9999)
    reason=forms.ChoiceField(label="原因",choices=[("","请选择")]+[
        (s,s) for s in ("待料","等待上道工序","设备故障","返工等待","缺人","其他")])
    note=text("现场情况与处理结果")

    def __init__(self,data,plans):
        super().__init__(data)
        self.fields["plan"].choices=[("","请选择")]+list(plans.items())
        for field in ("start","end"):
            self.fields[field].required=True

    def clean(self):
        data=super().clean()
        start,end=data.get("start"),data.get("end")
        if not start or not end:
            return data
        # Django accepts date-only input as midnight. Downtime requires an
        # explicitly recorded time for both endpoints, including midnight.
        if any(not re.search(r"[Tt\s][0-9]{1,2}:?[0-9]{2}", str(self[key].data)) for key in ("start", "end")):
            raise ValidationError("请填写日期和时分，跨夜停工请分别确认开始和复工时间。")
        local_start, local_end = timezone.localtime(start), timezone.localtime(end)
        if any(t.second or t.microsecond for t in (start, end, local_start, local_end)):
            raise ValidationError("请按分钟登记。")
        if end>timezone.now() or end<=start or end-start>timedelta(hours=24):
            raise ValidationError("请核对已结束的停工时段，单次不超过 24 小时。")
        data["minutes"]=int((end-start).total_seconds()//60)
        data["day"]=local_start.date().isoformat()
        data["start"]=local_start.strftime("%Y-%m-%d %H:%M")
        data["end"]=local_end.strftime("%Y-%m-%d %H:%M")
        return data


class Cancel(forms.Form):
    original=forms.ChoiceField(label="误报的时段")
    explanation=text("撤回原因")


def records(snapshot):
    voided={r.details["original"]:r.details["explanation"] for r in snapshot["groups"]["idle_cancel"]}
    plans={k:f'{p.details["item"]} · {p.details["process"]} / {p.details["station"]}'
           for k,p in snapshot["plans"].items()}
    rows=[]
    for row in reversed(snapshot["groups"]["idle"]):
        d=row.details
        rows.append(dict(pk=str(row.pk),data=d,label=plans[d["plan"]],void=voided.get(str(row.pk)),
                         lost=d["minutes"]*d["people"]))
    return plans,rows


@transaction.atomic
def record(request,order,limited,action,data):
    current=lock_for_work(request,order,limited)
    snap=state(current)
    require(not snap["released"],"已放单，只可查看记录。")
    plans,rows=records(snap)
    if action=="idle_cancel":
        if limited:
            raise PermissionDenied
        require(any(not r["void"] and r["pk"]==data["original"] for r in rows),"请重新核对撤回对象。")
    else:
        require(data["plan"] in plans,"请重新选择本单工序。")
        for row in rows:
            prev=row["data"]
            if not row["void"] and prev["plan"]==data["plan"]:
                require(data["end"]<=prev["start"] or data["start"]>=prev["end"],
                        "与本单同一工序已有时段重叠，请核对。")
    TradeStep.objects.create(order=current,actor=request.user,kind=action,details=data)
    current.revision+=1
    current.save(update_fields=["revision","updated"])


def downtime(request,order,limited):
    snapshot=state(order)
    plans,entries=records(snapshot)
    action=request.POST.get("action")
    if request.method=="POST" and (action not in ("idle","idle_cancel") or limited and action!="idle"):
        raise PermissionDenied
    form=Interval(request.POST if action=="idle" else None,plans)
    cancel=Cancel(request.POST if action=="idle_cancel" else None)
    cancel.fields["original"].choices=[("","请选择")]+[
        (r["pk"],f'{r["label"]} · {r["data"]["start"]} 至 {r["data"]["end"]}') for r in entries if not r["void"]]
    active=cancel if action=="idle_cancel" else form
    if active.is_valid():
        try:
            record(request,order,limited,action,active.cleaned_data)
        except ValidationError as exc:
            active.add_error(None,exc)
        else:
            return redirect(f"{request.path}?order={order.pk}&tab=report&idle=1")
    return render(request,"enterprise_portal/trade_downtime.html",dict(
        order=order,form=form,cancel=cancel,entries=entries,limited=limited,
        writable=plans and not snapshot["released"],total=sum(r["lost"] for r in entries if not r["void"])))
