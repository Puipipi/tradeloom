"""Owner-entered eligibility dates, independent of login and order permissions."""
from django import forms
from django.db.models import Q

from .models import StaffPeriod, TradeContact
from .trade_logic import require, state


class PeriodForm(forms.ModelForm):
    employment = forms.ChoiceField(label="用工类型", required=False, choices=[
        ("", "未注明"), ("长期", "长期"), ("临时", "临时"), ("暑期", "暑期"), ("班组", "班组")])

    class Meta:
        model = StaffPeriod
        fields = ("employment", "first_day", "last_day")
        labels = {"first_day": "预计到岗日", "last_day": "最晚在岗日（含当天）"}
        widgets = {k: forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}) for k in ("first_day","last_day")}

    def clean(self):
        data = super().clean()
        if data.get("first_day") and data.get("last_day") and data["first_day"] > data["last_day"]:
            self.add_error("last_day", "最晚在岗日不能早于到岗日。")
        return data

    def save_for(self, contact):
        period = self.save(commit=False)
        period.contact = contact
        period.save()


class StaffingTrial(forms.Form):
    skill = forms.CharField(label="岗位或技能关键词", max_length=80)
    needed = forms.IntegerField(label="全程需要人数", min_value=1, max_value=100000)
    since = forms.DateField(label="开始日期", input_formats=["%Y-%m-%d"],
                            widget=forms.DateInput(attrs={"type": "date"}))
    until = forms.DateField(label="结束日期", input_formats=["%Y-%m-%d"],
                            widget=forms.DateInput(attrs={"type": "date"}))

    def clean(self):
        data = super().clean()
        if data.get("since") and data.get("until") and data["since"] > data["until"]:
            self.add_error("until", "结束日期不能早于开始日期。")
        return data

    def estimate(self, cards):
        data = self.cleaned_data
        active = 0
        groups = {label: [] for label in ("全程在岗", "候选或待到岗", "需另核人数或日期", "无法全程覆盖")}
        records = (cards.filter(specialty__icontains=data["skill"]).exclude(status="已离岗")
                   .select_related("period").order_by("label"))
        for card in records.iterator(chunk_size=100):
            period = getattr(card, "period", None)
            kind = period.employment if period else ""
            if card.status in {"候选", "待到岗"}:
                label = "候选或待到岗"
            elif not kind or kind == "班组" or (kind in {"临时", "暑期"} and
                    not (period.first_day and period.last_day)):
                label = "需另核人数或日期"
            elif availability(card, data["since"], data["until"]):
                label = "无法全程覆盖"
            else:
                label = "全程在岗"
                active += 1
            groups[label].append((card.pk, card.label))
        return dict(groups=groups.items(), active=active, needed=data["needed"], gap=max(0, data["needed"]-active))


def covering(first, last):
    return (Q(kind="staff", status="在岗") &
            (Q(period__first_day__isnull=True) | Q(period__first_day__lte=first)) &
            (Q(period__last_day__isnull=True) | Q(period__last_day__gte=last)))


def availability(card, first, last):
    if card.status != "在岗":
        return "尚未确认在岗"
    period = getattr(card, "period", None)
    if period and period.first_day and first < period.first_day:
        return "未到到岗日"
    if period and period.last_day and last > period.last_day:
        return "超出在岗日期"
    return ""


def check_plan(order, row, previous):
    # Old orders may name a production line that has no personnel record.
    changed = []
    for key, stage in state(order)["plans"].items():
        if not stage.left or stage.details["item"] != row.details["item"]:
            continue
        old = previous["plans"].get(key)
        if not old or (old.begin, old.finish) != (stage.begin, stage.finish):
            changed.append(stage)
    names = {stage.details["operator"] for stage in changed}
    records = TradeContact.objects.select_related("period").select_for_update(of=("self",)).filter(
        owner_id=order.owner_id, kind="staff", label__in=names).order_by("pk")
    cards = {record.label: record for record in records}
    for stage in changed:
        card = cards.get(stage.details["operator"])
        if not card:
            continue
        reason = availability(card, stage.begin, stage.finish)
        require(not reason, f'{stage.details["process"]} 预计排期 {stage.begin} 至 {stage.finish}，'
                f'{card.label} {reason}。请核实人员与分工或另选负责人。')
