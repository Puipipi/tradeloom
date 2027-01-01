"""Owner-entered eligibility dates, independent of login and order permissions."""
from django import forms
from django.db.models import F, Prefetch, Q
from django.utils import timezone

from .models import StaffPeriod, StaffReview, TradeContact
from .trade_forms import ExplicitCheck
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


SKILLS = [(s, s) for s in ("机卷", "手结花", "质检")]


def staff_facts(card):
    period = getattr(card, "period", None)
    return dict(label=card.label, specialty=card.specialty, status=card.status,
                employment=period.employment if period else "",
                first_day=str(period.first_day or "") if period else "",
                last_day=str(period.last_day or "") if period else "")


class SkillReview(forms.Form):
    review_result = forms.ChoiceField(label="本次人工复核", required=False, choices=[
        ("", "本版未核实"), ("已核实", "已核实所选技能"), ("待复核", "待复核"), ("暂停储备", "暂停储备")])
    skill_tags = forms.MultipleChoiceField(label="本次人工核实的技能", required=False, choices=SKILLS,
                                            widget=forms.CheckboxSelectMultiple)
    review_day = forms.DateField(label="实际复核日", required=False, input_formats=["%Y-%m-%d"],
                                 widget=forms.DateInput(attrs={"type": "date"}))
    review_basis = forms.CharField(label="试工记录、复核依据或暂停原因", required=False, max_length=300)
    review_confirm = forms.BooleanField(label="本人已核对本次记录与技能，不代替到岗确认", widget=ExplicitCheck, required=False)

    def clean(self):
        d = super().clean()
        if self.errors or not (any(d.values()) or self.data.get("review_confirm")):
            return d
        if not all(d.get(k) for k in ("review_result", "review_day", "review_basis", "review_confirm")):
            raise forms.ValidationError("请填齐人工复核结论、日期、依据并确认，或将本栏全部留空。")
        if d["review_day"] > timezone.localdate():
            self.add_error("review_day", "复核日不能晚于今天。")
        if (d["review_result"] == "已核实") != bool(d["skill_tags"]):
            self.add_error("skill_tags", "已核实时请选择实际核实的技能，其他结论请勿勾选。")
        return d

    def save_for(self, card):
        d = self.cleaned_data
        snapshot = staff_facts(card)
        snapshot.update(result=d["review_result"] or "未核实", skills=d["skill_tags"],
                        day=str(d["review_day"] or ""), basis=d["review_basis"])
        StaffReview.objects.create(contact=card, revision=card.version, snapshot=snapshot)


def with_reviews(cards):
    current = StaffReview.objects.filter(revision=F("contact__version"))
    return cards.select_related("period").prefetch_related(
        Prefetch("staff_reviews", queryset=current, to_attr="current_reviews"))


def current_assessment(card):
    if card.current_reviews:
        snapshot = card.current_reviews[0].snapshot
        if all(snapshot.get(k) == v for k, v in staff_facts(card).items()):
            return snapshot
    return None


class StaffingTrial(forms.Form):
    skill = forms.CharField(label="岗位或技能关键词（文字查找）", required=False, max_length=80)
    verified_skill = forms.ChoiceField(label="仅核对指定技能（按本版人工复核）", required=False,
                                       choices=[("", "不限复核结果，按关键词估算"), *SKILLS])
    needed = forms.IntegerField(label="全程需要人数", min_value=1, max_value=100000)
    since = forms.DateField(label="开始日期", input_formats=["%Y-%m-%d"],
                            widget=forms.DateInput(attrs={"type": "date"}))
    until = forms.DateField(label="结束日期", input_formats=["%Y-%m-%d"],
                            widget=forms.DateInput(attrs={"type": "date"}))

    def clean(self):
        data = super().clean()
        if not data.get("skill") and not data.get("verified_skill"):
            raise forms.ValidationError("请填写岗位关键词，或选择已核实技能。")
        if data.get("since") and data.get("until") and data["since"] > data["until"]:
            self.add_error("until", "结束日期不能早于开始日期。")
        return data

    def estimate(self, cards):
        data = self.cleaned_data
        active = 0
        groups = {label: [] for label in ("全程在岗", "候选或待到岗", "需另核人数或日期", "无法全程覆盖")}
        exact = data["verified_skill"]
        records = cards.filter(specialty__icontains=data["skill"]).exclude(status="已离岗").order_by("label")
        reserve = 0
        if exact:
            groups = {label: [] for label in ("全程在岗", "储备待人工确认", "需另核人数或日期", "无法全程覆盖")}
            records = with_reviews(records.prefetch_related(None))
        else:
            records = records.select_related("period")
        for card in records.iterator(chunk_size=100):
            period = getattr(card, "period", None)
            kind = period.employment if period else ""
            if exact:
                review = current_assessment(card)
                if not review or review["result"] != "已核实" or exact not in review["skills"]:
                    continue
                candidate = card.status in {"候选", "待到岗"}
                if (kind not in {"长期", "临时", "暑期"} or (candidate and not period.first_day)
                        or (kind in {"临时", "暑期"} and not (period.first_day and period.last_day))):
                    label = "需另核人数或日期"
                elif ((period.first_day and period.first_day > data["since"])
                      or (period.last_day and period.last_day < data["until"])
                      or (not candidate and card.status != "在岗")):
                    label = "无法全程覆盖"
                elif candidate:
                    label = "储备待人工确认"
                    reserve += 1
                else:
                    label = "全程在岗"
                    active += 1
            elif card.status in {"候选", "待到岗"}:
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
        return dict(groups=groups.items(), active=active, verified_skill=exact, reserve=reserve, needed=data["needed"], gap=max(0, data["needed"]-active))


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
