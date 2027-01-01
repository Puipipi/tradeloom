"""Owner-entered company dates. The deadlines board provides permissions and the write transaction."""
from copy import copy

from django import forms
from django.db.models import Case, Count, Q, When
from django.http import HttpResponseBadRequest
from django.shortcuts import render
from django.urls import reverse

from . import deadlines
from .models import CompanyMilestone, ComplianceMilestoneEvent
from .save_confirmation import confirmed_redirect, consume_confirmation


CATEGORIES = ("工商办理", "实缴", "减资", "财税")
TEMPLATE = "enterprise_portal/deadlines.html"
STATES = {"open": "待办理", "due": "已到提醒日", "later": "未到提醒日", "closed": "已办结"}


class CompletionForm(forms.Form):
    done_on = deadlines.calendar_field("办结日期")
    evidence = forms.CharField(
        label="办结依据（回单编号、存放位置或经办记录）", max_length=600,
        error_messages={"required": "请填写办结依据，便于日后核对。"},
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def __init__(self, data, now):
        super().__init__(data, initial={"done_on": now})
        self.now = now
        self.fields["done_on"].widget.attrs["max"] = now.isoformat()

    def clean_done_on(self):
        value = self.cleaned_data["done_on"]
        if value > self.now:
            raise forms.ValidationError("办结日期不能晚于今天。")
        return value


class ReopenForm(forms.Form):
    reason = forms.CharField(label="重新打开的原因", required=False, max_length=600, widget=forms.Textarea(attrs={"rows": 2}))


def _snapshot(item):
    return dict(title=item.title, category=item.category, contact=item.contact, details=item.details,
                due=item.due.isoformat(), remind_on=item.remind_on.isoformat(), lead_days=item.lead_days,
                done_on=item.done_on.isoformat() if item.done_on else "")


def _persist(item, previous, actor, event, note):
    # On first change preserve exactly what was there, without inventing a historical actor or time.
    if previous is not None:
        ComplianceMilestoneEvent.objects.get_or_create(
            milestone=previous, revision=previous.revision,
            defaults={"event": "legacy", "snapshot": _snapshot(previous)},
        )
        item.revision += 1
    item.save()
    ComplianceMilestoneEvent.objects.create(
        milestone=item, revision=item.revision, event=event, snapshot=_snapshot(item), actor=actor, note=note,
    )


def index(request, now):
    """Only the four owner-managed categories. Use the board's exact due predicate."""
    data = request.GET
    state = data.get("state", "open")
    if (request.method != "GET" or state not in STATES or set(data) - {"compliance", "state", "m"}
            or any(len(values) != 1 for _, values in data.lists())):
        return HttpResponseBadRequest("请重新选择事项范围。")
    items = CompanyMilestone.objects.filter(owner=request.user, category__in=CATEGORIES)
    due, _ = deadlines.reminder_filters(now)
    filters = {"open": Q(done_on=None), "due": due, "later": Q(done_on=None, remind_on__gt=now),
               "closed": Q(done_on__isnull=False)}
    counts = items.aggregate(**{name: Count("pk", filter=f) for name, f in filters.items()})
    tabs = [(name, label, counts[name]) for name, label in STATES.items()]
    # Use the board's urgency order even if many later dates have a longer lead time.
    order = ("-done_on", "pk") if state == "closed" else (Case(When(due, then=0), default=1), "due", "pk")
    page = deadlines.rows(request, items.filter(filters[state]).order_by(*order), "m")
    return render(request, TEMPLATE, dict(compliance=True, tabs=tabs, state=state, matters=page, now=now))


def editor(request, context, entry):
    """The caller has already resolved the owner key and locked the milestone on POST."""
    posting = request.method == "POST"
    new = entry._state.adding
    data = request.POST
    action = data.get("action") if posting else None
    now = context["now"]
    home = reverse("enterprise-deadlines")
    scoped = "compliance" in request.GET
    state = request.GET.get("state", "open") if scoped else "open"
    page = request.GET.get("m", "1")
    if not (page.isascii() and page.isdecimal() and 0 < len(page) <= 9 and not page.startswith("0")):
        page = "1"
    if state not in STATES:
        return HttpResponseBadRequest("请重新选择事项范围。")
    query = f"compliance=1&state={state}&m={page}" if scoped else context["pending_query"]
    suffix = "&" + query if query else ""
    selector = "new=1" if new else f"edit={entry.pk}"
    context.update(compliance=True, entry=entry, existing=not new, target=f"{home}?{selector}{suffix}",
                   back=home + ("?" + query if query else ""))
    if not new:
        deadlines.annotate(entry, now)
        if (context["pending_query"] and not entry.done_on and entry.remind_on <= now
                and request.GET.urlencode() == f"{selector}{suffix}"):
            context["back"] += f"#matter-{entry.pk}"
        context["history"] = entry.compliance_events.select_related("actor")
        context["saved"] = (request.GET.get("save_revision") == str(entry.revision)
                            and consume_confirmation(request, key="compliance_milestone"))
    if posting:
        if (request.FILES or any(len(v) != 1 for _, v in data.lists()) or action not in {"save", "done", "reopen"}
                or (new and action != "save")):
            return HttpResponseBadRequest("请一次只办理一条事项。")
        # A general-board edit can change another category into a compliance reminder.
        needs_id = entry.category in CATEGORIES or action != "save" or "milestone" in data
        if not new and (data.get("revision") != str(entry.revision)
                        or (needs_id and data.get("milestone") != str(entry.pk))
                        or bool(entry.done_on) != (action == "reopen")):
            return render(request, TEMPLATE, {"conflict": True, "pending_query": query}, status=409)

    # ModelForm validation may mutate the instance. Never show submitted edits as the saved evidence.
    item = copy(entry) if not new else entry
    form = context["form"] = deadlines.MilestoneForm(data if action == "save" else None, instance=item)
    form.fields["category"].choices = [(name, name) for name in CATEGORIES]
    if not new:
        context["handling"] = (ReopenForm(data if action == "reopen" else None) if entry.done_on
                               else CompletionForm(data if action == "done" else None, now))
    if not posting:
        return render(request, TEMPLATE, context)

    selected = form if action == "save" else context["handling"]
    allowed = {"action", "revision", "csrfmiddlewaretoken", *selected.fields}
    if not new:
        allowed.add("milestone")
    if set(data) - allowed:
        return HttpResponseBadRequest("请分开提交事项修改与办理记录。")
    if not selected.is_valid():
        return render(request, TEMPLATE, context)
    if action == "done":
        item.done_on = selected.cleaned_data["done_on"]
    elif action == "reopen":
        item.done_on = None
    note = selected.cleaned_data.get("evidence") or selected.cleaned_data.get("reason", "")
    _persist(item, None if new else entry, request.user, "create" if new else action, note)
    url = f"{home}?edit={item.pk}{suffix}&save_revision={item.revision}"
    return confirmed_redirect(request, url, key="compliance_milestone")
