"""Present a subset of the already authorized risk dashboard, without new reads."""
from datetime import timedelta

from django import template
from django.core.paginator import Paginator

register = template.Library()


@register.simple_tag
def journey_detail(request, risks, agenda, today):
    kind = request.GET.get("reminder")
    if request.method != "GET" or kind not in ("delivery", "contact") or risks["selected"]:
        return None

    segment = request.GET.get("segment", "")
    options = ("reached", "upcoming") if kind == "delivery" else ("directory", "customer")
    # Legacy undated totals open today's list. A dated chart or page must match this day.
    dates = request.GET.getlist("asof")
    if (len(request.GET.getlist("reminder")) != 1 or len(request.GET.getlist("segment")) > 1
            or (segment and segment not in options)
            or ((segment or dates) and dates != [today.isoformat()])):
        return {"incomplete": True, "invalid_window": True}

    # Match serializer IDs over the complete authorized list before paging.
    # An empty event_id explicitly marks a risk outside the delivery metric.
    rows = []
    seen = set()
    if kind == "delivery":
        source = risks["page"].paginator
        for row in source.object_list:
            if not row or not row.get("pk") or row.get("events") is None:
                return {"incomplete": True}
            for event in row["events"]:
                key = event and event.get("event_id")
                if key == "":
                    continue
                if key != f"delivery:{row['pk']}" or key in seen:
                    return {"incomplete": True}
                if not row.get("due") or not event.get("tab") or "shipping" not in event:
                    return {"incomplete": True}
                seen.add(key)
                if not segment or segment == ("reached" if row["due"] <= today else "upcoming"):
                    rows.append((row, event))
    else:
        source = agenda.paginator
        for task in source.object_list:
            key = task and task.get("task_id")
            if not isinstance(key, str) or key in seen:
                return {"incomplete": True}
            category, _, pk = key.partition(":")
            if not pk.strip():
                return {"incomplete": True}
            seen.add(key)
            if category in ("milestone", "purchase"):
                continue
            if category not in ("directory", "customer") or not task.get("day") or not task.get("url"):
                return {"incomplete": True}
            if task["day"] <= today and (not segment or segment == category):
                rows.append((None, task))
    paginator = Paginator(rows, source.per_page)
    number = request.GET.get("page")
    focus = request.GET.get("focus")
    selected = None
    if focus:
        field = "event_id" if kind == "delivery" else "task_id"
        for index, (_, item) in enumerate(rows):
            if item[field] == focus:
                number = index // paginator.per_page + 1
                selected = focus
                break
    page = paginator.get_page(number)
    page.selected_id = selected
    page.missing_selection = bool(focus and not selected)
    page.segment = segment
    if segment == "upcoming":
        page.start = today + timedelta(days=1)
        page.end = today + timedelta(days=7)
    else:
        page.end = today
    return page
