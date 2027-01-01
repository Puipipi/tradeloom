"""Owner's read-only queue. Financial clearance is never a delivery receipt."""
from collections import defaultdict
from datetime import date
from decimal import Decimal, DecimalException
from hashlib import sha256
import json
from urllib.parse import urlencode

from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.db.models import Exists, OuterRef, Q
from django.http import Http404
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .email_login import is_verified_enterprise_session
from .models import OrderAttachment, TradeStep
from .policy import can_view_business_workflows
from .trade_documents import review_list
from .trade_forms import CURRENCIES
from .trade_logic import show
from .trade_payment_check import valid_payment

try:
    # Keep the optional integration switch used by older editions and tests.
    # A missing effective projection must not silently fall back to gross AR.
    from .trade_reconciliation import effective_ledger as _order_ledger
except ImportError as exc:
    if exc.name != __package__ + ".trade_reconciliation":
        raise
    _order_ledger = None

try:
    from .trade_bl_release import bill_conflict
except ModuleNotFoundError as exc:
    if exc.name != __package__ + ".trade_bl_release":
        raise
    bill_conflict = None


try:
    from .trade_domains import for_owner
except ModuleNotFoundError as exc:
    if exc.name != __package__ + ".trade_domains":
        raise
    for_owner = None


GROUPS = {"unsent": "已付未发", "receipt": "已发待回执", "review": "待核对"}
KINDS = ("contract", "payment", "finance_review", "paper", "paper_check", "pack",
         "ship", "release", "export_event", "attachment", "transit")
BAD = (KeyError, ValueError, TypeError, AttributeError, DecimalException, ValidationError, OverflowError)


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _valid_split(rows):
    # Same invariants as check_receipt_allocation. Never count receipt_total as an order payment.
    first = rows[0]
    if len(rows) == 1 and first.details.get("receipt_total") in (None, ""):
        return True
    seen, shares, gross = set(), Decimal(0), None
    for row in rows:
        data = row.details
        total = data.get("receipt_total")
        if (row.order_id in seen or row.order.customer != first.order.customer
                or row.order.currency != first.order.currency or data.get("direction") != "客户到账"
                or data.get("day") != first.details.get("day") or not valid_payment(data)
                or not valid_payment(dict(data, amount=total))):
            return False
        if gross is not None and gross != Decimal(str(total)):
            return False
        gross = Decimal(str(total))
        shares += Decimal(str(data["amount"]))
        seen.add(row.order_id)
    return shares <= gross


def _finance(order, groups, references, issues):
    receipts = [row for row in groups["payment"] if row.details.get("direction") != "实际支出"]
    if not receipts:
        return None
    shared = {}
    for row in receipts:
        data = row.details
        key = _text(data.get("ref")).casefold()
        if (not key or not valid_payment(data) or data["day"] > timezone.localdate().isoformat()
                or order.currency not in CURRENCIES or data.get("currency", order.currency) != order.currency):
            issues.append("流水编号、日期、币种或金额待核对")
        elif key in references:
            shared.update((r.pk, r) for r in references[key])
            issues.append("同号流水重复或分配依据冲突，暂停合计")
    papers = []
    ledger = {}
    try:
        if groups["paper"]:
            papers = review_list(order, {"groups": groups, "rows": groups["payment"]}, "payment")
            keys = {_text(row.details.get("ref")).casefold() for row in receipts}
            for paper in papers:
                if (paper["status"] != "已跳过" and _text(paper["ref"]).casefold() in keys
                        and paper["issues"]):
                    issues.append("同号回款单与流水待核对，暂停合计")
        if _order_ledger:
            # Retain the exact owner-scoped payment and withdrawal set. The
            # effective ledger independently verifies any ERP credit basis.
            rows = sorted(groups["contract"] + groups["payment"] + groups["finance_review"], key=lambda r: r.pk)
            current = _order_ledger(order, rows=rows)
            if (current["order_id"] != str(order.pk) or current["revision"] != order.revision
                    or current["currency"] != order.currency):
                issues.append("应收依据已变化，请重新核对")
            else:
                ledger = current
        else:
            issues.append("未接入独立核销，请核对银行流水")
    except DatabaseError:
        issues.append("暂时无法核实应收和退款依据，暂停合计")
    except BAD:
        issues.append("核销依据格式异常，暂停合计")
    ar = ledger.get("ar", {"total": None, "net": None, "verified_net": None, "cleared": False})
    if ar.get("issue"):
        issues.append(ar["issue"])
    if ar.get("cleared") and (ar.get("open") != 0 or ar.get("total") is None
                              or ar.get("total") != ar.get("net") or ar.get("verified_net") != ar.get("net")):
        issues.append("应收与逐笔核销净额不符，暂停合计")
    if issues and ar.get("cleared"):
        ar = dict(ar, cleared=False)
    if not issues and ar.get("net") == 0:
        return None
    if not issues and not ar.get("cleared"):
        balance = ar.get("open")
        issues.append(("尚有尾款" if balance > 0 else "超收待核对") if balance else "逐笔核销未完成")
    statuses = {entry["id"]: entry["status"] for entry in ledger.get("payments", [])}
    return dict(ar=ar, receipts=[(row, statuses.get(row.pk, "待核对")) for row in receipts],
                shared=[row for row in shared.values() if row.order_id != order.pk], papers=papers)


def _shipment(groups, issues):
    departure = None
    previous, previous_stage = "", -1
    stages = ("已订舱", "已报关", "已出运", "已交提单副本")
    today = timezone.localdate().isoformat()
    for row in groups["ship"]:
        d = row.details
        day, stage = _text(d.get("day")), _text(d.get("stage"))
        try:
            if (date.fromisoformat(day).isoformat() != day or not previous <= day <= today
                    or not _text(d.get("ref")) or stage not in stages
                    or stages.index(stage) <= previous_stage):
                raise ValueError
        except ValueError:
            issues.append("出运日期、阶段或凭据待核对")
            continue
        previous, previous_stage = day, stages.index(stage)
        if stage == "已出运":
            departure = row
    if not departure and (groups["release"] or any(r.details.get("stage") == stages[-1] for r in groups["ship"])):
        issues.append("缺少可核实的实际出运记录")
    if bill_conflict and bill_conflict(groups):
        issues.append("取得的提单号与交副本记录不一致")
    return departure


def _project(order, rows, conflicts):
    groups, issues = defaultdict(list), []
    for row in rows:
        if not isinstance(row.details, dict):
            issues.append("原记录不完整")
            row.details = {}
        groups[row.kind].append(row)
    finance = _finance(order, groups, conflicts, issues)
    if not finance:
        return None
    departure = _shipment(groups, issues)
    packages = defaultdict(list)
    for row in groups.get("pack", ()):
        key = _text(row.details.get("item"))
        if not key:
            issues.append("装箱记录缺少款号")
            continue
        packages[key].append(row)
    for versions in packages.values():
        d = versions[-1].details
        try:
            first, end, boxes = (int(str(d[field])) for field in ("first", "end", "boxes"))
            if first < 1 or end < first or end - first + 1 != boxes:
                raise ValueError
        except (KeyError, ValueError):
            issues.append("装箱范围与箱数待核对")
    unresolved = {}
    for event in groups["export_event"]:
        data = event.details
        if data.get("event") == "issue":
            unresolved[event.pk] = event
        elif data.get("event") == "resolve" and isinstance(data.get("source_step"), int):
            unresolved.pop(data["source_step"], None)
    status = "review" if issues else "receipt" if departure else "unsent"
    return dict(order=order, status=status, label=GROUPS[status], departure=departure,
                latest=groups["ship"][-1] if groups["ship"] else None, released=bool(groups["release"]),
                transit=groups["transit"][-1] if groups["transit"] else None,
                packages=dict(packages), count=len(packages), groups=dict(groups), outstanding=list(unresolved.values()),
                issues=list(dict.fromkeys(issues)), **finance)


def _items(user, q, packing):
    owner = TradeStep.objects.filter(order__owner=user)
    # Bind receipt checks and shipment evidence to one database statement. Searching
    # narrows the visible orders, never the owner-wide duplicate reference check.
    has_payment = owner.filter(kind="payment", order_id=OuterRef("order_id"))
    selected = Q(kind__in=KINDS) & Q(Exists(has_payment))
    if not packing:
        selected &= ~Q(kind="pack")
    selected &= ~Q(kind="attachment") | Q(actor=user)
    if q:
        selected &= Q(order__customer__icontains=q) | Q(order__number__icontains=q)
    rows = (owner.filter(Q(kind="payment") | selected).select_related("order")
            .only("id", "order_id", "kind", "created", "details", "actor_id", "order__id",
                  "order__customer", "order__number", "order__due", "order__revision", "order__currency",
                  "order__owner_id", "order__updated")
            .order_by("pk"))
    refs, batches = defaultdict(list), defaultdict(list)
    if q:
        rows = rows.annotate(matches=Q(order__customer__icontains=q) | Q(order__number__icontains=q))
    for row in rows.iterator(chunk_size=500):
        if row.kind == "payment" and isinstance(row.details, dict):
            key = _text(row.details.get("ref")).casefold()
            if key:
                refs[key].append(row)
        if not q or row.matches:
            batches[row.order_id].append(row)
    conflicts = {key: refs[key] for key in refs if not _valid_split(refs[key])}
    for batch in batches.values():
        item = _project(batch[0].order, batch, conflicts)
        if item:
            yield item


def _summary(items):
    totals = defaultdict(Decimal)
    for item in items:
        if item["status"] != "review":
            totals[item["order"].currency] += item["ar"]["net"]
    return dict(customers=len({item["order"].customer for item in items}), orders=len(items),
                packages=sum(item["count"] for item in items),
                amounts=[(code, show(amount)) for code, amount in sorted(totals.items())])


def _detail(item, user, source):
    for versions in item["packages"].values():
        for n, row in enumerate(versions, 1):
            row.edition = n
            row.digest = sha256(json.dumps(row.details, ensure_ascii=False, sort_keys=True,
                                           separators=(",", ":")).encode("utf-8")).hexdigest()
    files = item["groups"].get("attachment", [])
    present = set(OrderAttachment.objects.filter(step__order=item["order"], step__order__owner=user,
                                                step__kind="attachment", step__actor=user).exclude(content=b"")
                  .values_list("step_id", flat=True))
    for row in files:
        row.available = row.pk in present
    if source:
        match = next((row for row in files if str(row.pk) == source and row.available), None)
        if not match:
            raise Http404
        original = OrderAttachment.objects.filter(step=match, step__order__owner=user, step__actor=user).first()
        if not original or not original.content:
            raise Http404
        match.digest = sha256(bytes(original.content)).hexdigest()
    # The existing detail template labels ar.total as the signed contract.
    # Keep the effective ledger and list untouched, including the net cash sum.
    ar = item["ar"]
    if ar.get("gross_total") is not None and ar["gross_total"] != ar["total"]:
        return dict(item, ar=dict(ar, total=ar["gross_total"], collectible=ar["total"]))
    return item


@never_cache
@require_GET
def paid_queue(request):
    if (not is_verified_enterprise_session(request) or not can_view_business_workflows(request.user)
            or request.headers.get("Sec-Fetch-Site") in {"cross-site", "same-site"}):
        raise PermissionDenied
    args = request.GET
    q, status = args.get("q", "").strip(), args.get("status", "")
    page, selected, source = args.get("page", "1"), args.get("order", ""), args.get("source", "")
    if (set(args) - {"q", "status", "page", "order", "source"} or any(len(v) != 1 for _, v in args.lists())
            or len(q) > 160 or "\x00" in q or (status and status not in GROUPS)
            or not page.isascii() or not page.isdecimal() or len(page) > 7 or int(page) < 1
            or ("order" in args and not selected) or ("source" in args and not (selected and source))):
        raise Http404
    packing = for_owner is None or for_owner(request.user.pk).allows("pack")
    items = list(_items(request.user, q, packing))
    groups = [(key, label, _summary([row for row in items if row["status"] == key]))
              for key, label in GROUPS.items()]
    visible = [item for item in items if not status or item["status"] == status]
    visible.sort(key=lambda item: (item["order"].due, item["order"].number))
    detail = None
    if selected:
        detail = next((item for item in visible if str(item["order"].pk) == selected), None)
        if not detail:
            raise Http404
        detail = _detail(detail, request.user, source)
    pages = Paginator(visible, 20).get_page(page)
    query = urlencode({"q": q, "status": status})
    return render(request, "enterprise_portal/erp_paid.html", dict(
        q=q, status=status, summary=_summary(visible), groups=groups, page=pages,
        query=query, back=query + "&page=" + str(pages.number), detail=detail,
        packing=packing, reconciliation=bool(_order_ledger)))
