"""Record inspections carried out by people. The application does not certify a site."""
from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import render
from django.utils import timezone

from .models import TradeStep
from .save_confirmation import confirmed_redirect, consume_confirmation
from .trade_floor import lock_for_work
from .trade_forms import count, date, option, text
from .trade_inspection import CHECKS, agreed_joints, check_joints, standard_items
from .trade_logic import floor_checks, require, state


PROCESS = {key: label for key, label in CHECKS.items() if key != "marks_ok"}


def process_fields(form, snapshot):
    fields = {
        "process_plan": forms.ChoiceField(label="抽查工序", required=False,
            error_messages={"invalid_choice": "请核对本单有效工序。"}, choices=[("", "不登记过程抽检")] + [
            (key, f'{r.details["item"]} · {r.details["process"]} · {r.details["station"]} · #{key}')
            for key, r in snapshot["plans"].items()]),
        "checked": count("抽查件数", required=False),
        "defects": count("不合格件数", 0, required=False),
        "joint_limit": count("每件约定最多接头数（无接头填 0）", 0, required=False),
        "joint_max": count("实查单件最多接头数", 0, required=False),
        **{k: forms.ChoiceField(label=v, required=False, choices=[
            ("", "请选择"), ("符合", "符合"), ("不符合", "不符合"), ("不适用", "不适用")
        ]) for k, v in PROCESS.items()},
    }
    points = [(key, code + " · " + point) for code, item in snapshot["items"].items()
              for key, point in zip(getattr(item, "proof_ids", []), getattr(item, "proof_checks", []))]
    if points:
        fields["checked_proof"] = forms.MultipleChoiceField(
            label="只勾选本款已核对通过的产前样要求", required=False, choices=points, widget=forms.CheckboxSelectMultiple)
    form.fields.update(fields)
    form.extra_names = tuple(fields)
    form.extra_inputs = [form[k] for k in fields]
    form.extra_title = "过程抽检 · 按工序核对确认样及工艺"
    form.extra_note = ("普通巡检留空。首次标准抽检将固定本款每件接头上限。抽查时请在上方写明抽样依据，按实填写件数并逐项选择。发现不合格请选择待整改。"
                       "本款此后须做标准出货抽检，另核条码、毛重和箱唛。")
    form.extra_open = form.is_bound and any(field.value() not in (None, "", []) for field in form.extra_inputs)


def validate_process(data, snapshot):
    require(snapshot["shipment"] not in ("已出运", "已交提单副本"), "已出运，不能补录过程抽检。")
    row = snapshot["plans"].get(data["process_plan"])
    require(row, "请重新选择工序。")
    code = row.details["item"]
    design = snapshot["items"][code]
    require(data["checked"] and data["defects"] is not None and
            data["defects"] <= data["checked"] <= int(design.details["qty"]), "请核对抽查及不合格件数。")
    agreed_joints(data, code, snapshot["groups"])
    check_joints(data)
    require(all(data[k] for k in PROCESS) and data["match_sample"] != "不适用", "请逐项核对工艺和确认样。")
    passed = set(data.pop("checked_proof", []))
    required = set(getattr(design, "proof_ids", []))
    require(passed <= required, "请只勾选本款核对点。")
    if "不符合" in [data[k] for k in PROCESS] or passed != required:
        require(data["defects"], "未通过项目请填写不合格件数。")
    require(not data["defects"] or data["result"] == "待整改", "不合格件须登记待整改。")
    data.update(item=code, process=row.details["process"], station=row.details["station"],
                checklist=[(label, data[k]) for k, label in PROCESS.items()],
                proof_results=[(point, key in passed) for key, point in
                               zip(getattr(design, "proof_ids", []), row.proof_checks)])


class Check(forms.Form):
    day = date("巡检日", today=True)
    inspector = text("现场检查人")
    zone = forms.ChoiceField(label="分区", choices=[("", "请选择")] +
        [(z, z) for z in "原料区 半成品区 包材区 成品区 待检区 作业工位 通道 其他".split()])
    place = text("具体位置")
    rule = text("现场检查标准、作业要求或检查表编号")
    findings = text("现场情况及已采取的措施", long=True)
    result = forms.ChoiceField(label="检查人结论", choices=[
        ("", "请按现场记录选择"), ("本次未见异常", "本次未见异常"), ("待整改", "待整改")])
    responsible = option("整改负责人（待整改必填）")
    due = date("整改期限（待整改必填）", required=False)

    def clean(self):
        data = super().clean()
        if not data.get("process_plan"):
            for key in getattr(self, "extra_names", ()):
                if data.pop(key, None) not in (None, "", []):
                    raise ValidationError("请为过程抽检选择工序。")
        if data.get("day") and data["day"] > timezone.localdate():
            self.add_error("day", "巡检日期不能晚于今天。")
        if data.get("result") == "待整改":
            if not data.get("responsible"):
                self.add_error("responsible", "请填整改负责人。")
            if not data.get("due") or data.get("day") and data["due"] < data["day"]:
                self.add_error("due", "请填不早于巡检日的整改期限。")
        elif data.get("responsible") or data.get("due"):
            raise ValidationError("已填写整改安排，请核对检查人结论。")
        return data


class Review(forms.Form):
    issue = forms.ChoiceField(label="未结事项")
    person = text("整改人或复查人")
    basis = text("整改经过、复查依据或退回原因", long=True)
    decision = forms.ChoiceField(label="下一步", choices=[("", "请选择"),
        ("待复查", "已整改，提交复查"), ("待整改", "复查未通过，退回整改"), ("复查通过", "复查通过，结项")])


@transaction.atomic
def save_check(request, order, limited, action, data):
    current = lock_for_work(request, order, limited)
    if action == "floor_review":
        issue = floor_checks(state(current)["groups"]).get(data["issue"])
        if data["decision"] == "待复查":
            require(issue and issue["status"] == "待整改", "只可提交待整改的事项。")
        else:
            if limited:
                raise PermissionDenied
            require(issue and issue["status"] == "待复查", "请先登记整改经过并提交复查。")
        data["day"] = timezone.localdate().isoformat()
    else:
        if data.get("process_plan"):
            validate_process(data, state(current))
        data = dict(data, day=data["day"].isoformat(), due=data["due"].isoformat() if data["due"] else "")
    TradeStep.objects.create(order=current, actor=request.user, kind=action, details=data)
    current.revision += 1
    current.save(update_fields=["revision","updated"])


def inspections(request, order, limited):
    snapshot = state(order)
    entries = floor_checks(snapshot["groups"])
    pending = {k:r for k,r in entries.items() if r["status"] in ("待整改","待复查")}
    action = request.POST.get("action")
    check = Check(request.POST if action == "floor_check" else None)
    process_fields(check, snapshot)
    review = Review(request.POST if action == "floor_review" else None)
    review.fields["issue"].choices = [("", "请选择问题")] + [
        (k, f'#{k} · {r["original"]["place"]} · {r["status"]}') for k,r in pending.items()
        if not limited or r["status"] == "待整改"]
    if limited:
        review.fields["decision"].choices = review.fields["decision"].choices[:2]
    if request.method == "POST":
        if action not in ("floor_check", "floor_review") or (limited and action == "floor_review"
                and request.POST.get("decision") not in ("", "待复查")):
            raise PermissionDenied
        form = check if action == "floor_check" else review
        if form.is_valid():
            try:
                save_check(request, order, limited, action, form.cleaned_data)
            except ValidationError as exc:
                form.add_error(None, exc)
            else:
                url = f"{request.path}?order={order.pk}&tab=report&inspection=1&saved=1"
                revision = int(request.POST["revision"]) + 1
                return confirmed_redirect(request, f"{url}&save_revision={revision}", key="trade_site_checks")
    ordered = sorted(entries.items(), key=lambda pair: (
        pair[0] not in pending, pair[1]["original"]["due"], -int(pair[0])))
    saved = (consume_confirmation(request, key="trade_site_checks")
             and request.GET.get("save_revision") == str(order.revision))
    return render(request, "enterprise_portal/trade_site_checks.html", dict(
        joint_limits=standard_items(snapshot["groups"]),
        order=order, saved=saved, check=check, review=review, entries=ordered, count=len(pending), limited=limited))
