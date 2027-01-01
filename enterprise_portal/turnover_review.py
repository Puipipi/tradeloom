"""Owner-only monthly drilldown and a private bookmark for a pair of closed months."""
import re
import uuid
from datetime import date
from urllib.parse import urlencode

from django.core import signing
from django.core.exceptions import PermissionDenied
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse

from .models import TurnoverBookmark
from .trade_turnover import months
from .turnover_detail import ChangedSeries, comparisons, context_facts, end_day, ledger


def _link(**query):
    return reverse("enterprise-trade-operations") + "?" + urlencode({"report": "turnover", **query})


def _complete(month, through, today):
    last = end_day(month)
    return last <= through and last < today


def _periods(data, through, today):
    return {row["month"]: row for row in data.get("series", [])
            if row["count"] and _complete(row["month"], through, today)}


def _problem(request, message, status=400, retry=None):
    return render(request, "enterprise_portal/trade.html", dict(
        title="每月收支", part="operations", turnover={"problem": message, "retry": retry}), status=status)


def _ticket(user, bookmark, selection=None):
    return signing.dumps([str(user.pk), str(bookmark.version) if bookmark else "", selection],
                         salt="trade.turnover.selection")


def _change(request, today):
    # An old page cannot replace another user's bookmark or a newer choice in a second tab.
    post = request.POST
    if (set(request.GET) != {"report"} or request.FILES or set(post) - {"ticket", "csrfmiddlewaretoken"}
            or len(post.getlist("ticket")) != 1 or len(post["ticket"]) > 768):
        raise PermissionDenied
    try:
        actor, version, choice = signing.loads(post["ticket"], salt="trade.turnover.selection")
    except signing.BadSignature:
        raise PermissionDenied from None
    if actor != str(request.user.pk):
        raise PermissionDenied
    current = TurnoverBookmark.objects.filter(owner=request.user)
    if choice is None:
        changed = version and current.filter(version=version).delete()[0]
        target = _link()
    else:
        through = date.fromisoformat(choice["through"])
        data = months(request.user, through, choice["currency"])
        periods = _periods(data, through, today)
        if (through > today or data.get("currency") != choice["currency"]
                or not {choice["month"], choice["compare"]} <= periods.keys()):
            return _problem(request, "所选月份已无法比较，请重新核对流水。", 409)
        values = dict(currency=choice["currency"], through=through,
                      month=date.fromisoformat(choice["month"] + "-01"),
                      compare=date.fromisoformat(choice["compare"] + "-01"))
        if version:
            changed = current.filter(version=version).update(version=uuid.uuid4(), **values)
        else:
            _, changed = TurnoverBookmark.objects.get_or_create(owner=request.user, defaults=values)
        target = _link(**choice) + "#comparison"
    if not changed:
        return _problem(request, "保存的对比已变更，请重新打开后再操作。", 409)
    return HttpResponseRedirect(target)


def review(request, today):
    # trade_page has already enforced verified session, origin, workflow owner and operations route.
    q = request.GET
    if len(q.getlist("report")) != 1:
        raise PermissionDenied
    if q["report"] == "turnover-pin" and request.method == "POST":
        return _change(request, today)
    if q["report"] != "turnover" or request.method != "GET":
        raise PermissionDenied
    if (set(q) - {"report", "through", "currency", "month", "compare", "page", "entry"}
            or any(len(values) != 1 or not values[0] for _, values in q.lists())
            or ({"compare", "page", "entry"} & q.keys() and "month" not in q)
            or ("month" in q and not {"through", "currency"} <= q.keys())
            or {"entry", "page"} <= q.keys()
            or any(not re.fullmatch(r"[1-9][0-9]{0,18}", q[k]) for k in ("page", "entry") if k in q)):
        return _problem(request, "明细链接不完整或重复，请重新选择月份。")
    try:
        through = date.fromisoformat(q.get("through", today.isoformat()))
        if (through.year < 2000 or through > today or
                ("through" in q and through.isoformat() != q["through"])):
            raise ValueError
    except ValueError:
        return _problem(request, "请填写有效的截止日期，不能晚于今天。")

    currency = q.get("currency")
    data = months(request.user, through, currency)
    # A bookmark can outlive the last posted entry. Keep the original empty
    # overview, but never silently select a different available currency.
    if currency and data["names"] and currency != data.get("currency"):
        return _problem(request, "这段时间没有该币种的收支记录。请重新选择。", 404,
                        retry=_link(through=through.isoformat()))
    bookmark = TurnoverBookmark.objects.filter(owner=request.user).first()
    if bookmark:
        saved = dict(currency=bookmark.currency, through=bookmark.through.isoformat(),
                     month=bookmark.month.isoformat()[:7], compare=bookmark.compare.isoformat()[:7])
        data.update(saved=saved, saved_url=_link(**saved) + "#comparison",
                    remove_ticket=_ticket(request.user, bookmark))
    window = dict(through=through.isoformat())
    data["currencies"] = [(c, _link(**window, currency=c)) for c in data["names"]]
    data["through"] = through
    if data["names"]:
        window["currency"] = data["currency"]
    data["chart"] = _link(**window) + "#monthly"
    points = {row["month"]: row for row in data.get("series", [])}
    for name, point in points.items():
        if point["count"]:
            point["url"] = _link(**window, month=name) + "#comparison"

    if "month" in q:
        name, compare = q["month"], q.get("compare")
        point = points.get(name)
        if not point or not point["count"]:
            return _problem(request, "该月份没有可计入的流水，请重新选择。", 404)
        closed = _periods(data, through, today)
        selected = dict(**window, month=name)
        point["facts"] = context_facts(request.user, currency, name, through)
        data.update(focus=point, alternatives=[m for m in reversed(closed) if m != name] if name in closed else [],
                    partial=name not in closed)
        if compare:
            if name == compare or name not in closed or compare not in closed:
                return _problem(request, "请选择两个不同且已有流水的完整月份。")
            other = points[compare]
            other["facts"] = context_facts(request.user, currency, compare, through)
            selected["compare"] = compare
            data.update(other=other, comparison=list(comparisons(point, other)),
                        swap=_link(**window, month=compare, compare=name) + "#comparison")
            if bookmark and saved == selected:
                data["is_saved"] = True
            else:
                data["save_ticket"] = _ticket(request.user, bookmark, selected)
        try:
            detail = ledger(request.user, currency, point, through, int(q.get("page", 1)), int(q.get("entry", 0)))
        except ChangedSeries:
            return _problem(request, "汇总后流水有变化，请重新打开走势再核对。", 409)
        if not detail:
            return _problem(request, "当前范围内没有这页或这笔流水，请重新选择。", 404)
        page = detail["page"]
        data["detail"] = detail
        data["selection"] = _link(**selected) + "#comparison"
        if page > 1:
            detail["previous"] = _link(**selected, page=page-1) + "#movements"
        if page < detail["pages"]:
            detail["next"] = _link(**selected, page=page+1) + "#movements"
        for row in detail["records"]:
            row["url"] = _link(**selected, entry=row["pk"]) + "#posting"
            if row is detail["picked"]:
                detail["back"] = _link(**selected, page=page) + "#movement-" + str(row["pk"])
    return render(request, "enterprise_portal/trade.html", dict(
        title="每月收支", part="operations", today=today, turnover=data))
