"""Small, account-bound projections for authenticated desktop assistants."""
import re
from uuid import UUID

from django.core import signing
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.db.models import prefetch_related_objects
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from workbench.customers.service import CustomerError, normalize_party_text
from workbench.models import OwnerSku

from . import trade_logic, workbooks
from .customer_insights import _alias_matches
from .dot_views import ACK_TIMEOUT
from .trade_decisions import delivery_status
from .email_login import is_verified_enterprise_session
from .models import (
    DotRun, OwnerCustomerProfile, TradeOrder,
    WorkbookPlanSourceCandidate, WorkbookProductionCandidate,
)
from .policy import is_enterprise_owner, ui_policy_snapshot


def _orders_page(orders, kind, key, result, owner_id):
    """Keep full-number lookup distinct from the installed tool's continuation key."""
    page = orders
    salt = f"assistant-orders:{owner_id}:{kind}"
    if key and kind != "order" and len(key) > TradeOrder._meta.get_field("number").max_length:
        if not key.startswith("next:"):
            return None
        try:
            stamp, pk = signing.loads(key[5:], salt=salt, max_age=1800)
        except signing.BadSignature:
            return None
        page = page.filter(Q(updated__lt=stamp) | Q(updated=stamp, pk__gt=pk))
    elif key:
        orders = page = orders.filter(number=key)
    rows = list(page.order_by("-updated", "pk")[:11])
    result.update(total=orders.count(), orders=[], has_more=len(rows) > 10)
    if result["has_more"]:
        last = rows[9]
        result["next_key"] = "next:" + signing.dumps([last.updated.isoformat(), last.pk.hex], salt=salt)
        result["continuation"] = "本页仅列10单。保持 kind 不变，把 next_key 作为 key 继续。统计数覆盖全部匹配订单，请勿跨页累加。"
    if kind == "delivery":
        result["pending_release"] = orders.exclude(steps__kind="release").count()
    rows = rows[:10]
    prefetch_related_objects(rows, "steps")
    return rows


def _channel_overview(request):
    """Project only the current owner's selected channel, never buyer or order examples."""
    from .trade_channels import ChannelTrial, channel_report

    args = request.GET
    if args.get("role") != "center":
        return JsonResponse({"ok": False}, status=403)
    keys = {"kind", "role", "report", "start", "end", "channel"}
    amounts = request.headers.get("X-TradeLoom-Channel-Amounts", "").split("|")
    if (set(args) != keys or any(len(args.getlist(k)) != 1 for k in keys)
            or args["kind"] != "overview" or args["report"] != "channels"
            or any(not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", args[k]) for k in ("start", "end"))
            or len(amounts) != 2 or any(x and not re.fullmatch(r"-?[0-9]{1,9}(?:\.[0-9]{1,6})?", x) for x in amounts)):
        return JsonResponse({"ok": False}, status=400)
    form = ChannelTrial(dict(start=args["start"], end=args["end"], channel=args["channel"],
                             spend=amounts[0], contribution=amounts[1]))
    if not form.is_valid():
        return JsonResponse({"ok": False}, status=400)
    fields = form.cleaned_data
    report = channel_report(request.user, **fields)
    row = next(r for r in report["basis"]["rows"] if r["name"] == report["channel"])
    summary = dict(start=fields["start"], end=fields["end"], channel=fields["channel"],
                   spend=fields["spend"], contribution=fields["contribution"],
                   inquiries=row["inquiries"], converted=row["converted"], rate=row["rate"],
                   acquired=row["new"], linked=row["linked"], labels=row["labels"], pending=report["basis"]["pending"],
                   cac=report.get("cost"), net=report.get("profit"), return_per_100=report.get("roi"))
    message = [
        f'{fields["start"]} 至 {fields["end"]}，{fields["channel"]}。',
        f'询盘 {row["inquiries"]} 条，成单 {row["converted"]} 条。新增计数 {row["new"]} 项'
        f'（档案 {row["linked"]} 份，未关联简称 {row["labels"]} 个）。',
    ]
    if summary["pending"]:
        message.append(f'另有 {summary["pending"]} 单身份待核对。')
    if fields["spend"] is not None:
        message.append(f'获客费用 {fields["spend"]} 元。')
    if fields["spend"] is None:
        message.append("未填获客费用，获客成本未知。")
    elif summary["cac"] is None:
        message.append("暂无可计入的新增项，获客成本未知。")
    else:
        message.append(f'按新增项试算，平均获客成本 {summary["cac"]} 元。')
    if fields["contribution"] is None:
        message.append("未填收益，扣费后收益和回报率未知。")
    else:
        message.append(f'扣获客费前收益 {fields["contribution"]} 元，扣费后收益 {summary["net"]} 元。')
        if summary["return_per_100"] is not None:
            message.append(f'每投入 100 元净回报 {summary["return_per_100"]} 元。')
    if fields["spend"] == 0:
        message.append("费用为零，回报率未知。" if fields["contribution"] is not None else "费用为零。")
    scope = ("仅本人业务单。各单首次跟进在本期才计询盘，成单统计截至期末。"
             "新增按本期客户首次签约时已登记的首次来源统计，含早期询盘，排除签约前已标明的老客。"
             "档案与未关联简称分别去重，可能重复或漏计，不等于实际人数。"
             "后续触点不分摊，「其他」不等于邮件，邮件的独立贡献未知。费用与扣获客费前的收益仅按所填人民币金额试算，"
             "不从合同或营业额推算，不自动扣除退款。")
    return JsonResponse(dict(ok=True, kind="overview", report="channels", summary=summary,
                             answer="".join(message), scope=scope), json_dumps_params={"ensure_ascii": False})


@never_cache
@require_GET
def records(request):
    user = request.user
    if not is_verified_enterprise_session(request) or not is_enterprise_owner(user):
        return JsonResponse({"ok": False}, status=403)
    policy = ui_policy_snapshot(user)
    if request.headers.get("X-TradeLoom-Revision") != policy["ui_revision"]:
        return JsonResponse({"ok": False}, status=403)
    caps = policy["capabilities"]
    if not caps["business_data"] or not caps["order_followup"] or (
            request.GET.get("kind") == "customer" and not caps["customer_insights"]):
        return JsonResponse({"ok": False}, status=403)
    args = request.GET
    kind = args.get("kind")
    if "report" in args or "X-TradeLoom-Channel-Amounts" in request.headers:
        # order_followup already requires the manual owner workflow permission.
        if (not caps["owner_tools"] or not caps["local_workbench"] or not caps["customer_insights"]
                or request.headers.get("Sec-Fetch-Site") in {"same-site", "cross-site"}):
            return JsonResponse({"ok": False}, status=403)
        return _channel_overview(request)
    # A listed workbook name may begin with spaces. Trimming can select a
    # different import or turn a supplied key into an unrequested listing.
    key = args.get("key", "")
    if kind != "source":
        key = key.strip()
    fields = {"kind", "key"}
    if kind == "inbox":
        fields.add("role")
    if kind == "source":
        fields.update(("sheet", "row", "column"))
    if (set(args) - fields or any(len(args.getlist(k)) != 1 for k in args)
            or len(key) > 255 or any(ord(c) < 32 for c in key)):
        return JsonResponse({"ok": False}, status=400)
    result = {"ok": True, "kind": kind}
    if kind == "source":
        imports = workbooks.own_imports(request)
        # The installed tool already accepts a key. Continuations cannot be
        # mistaken for an uploaded .xlsx filename or a workbook UUID.
        if not key or re.fullmatch(r"before:[a-f0-9]{32}", key):
            page = imports
            if key:
                cursor = imports.filter(pk=UUID(key[7:])).only("created_at").first()
                if cursor is None:
                    return JsonResponse({**result, "status": "not_found_or_ambiguous"})
                page = imports.filter(Q(created_at__lt=cursor.created_at) |
                                      Q(created_at=cursor.created_at, pk__lt=cursor.pk))
            rows = list(page.order_by("-created_at", "-pk").values("id", "display_name", "created_at")[:21])
            result.update(files=rows[:20], total=imports.count(), has_more=len(rows) > 20)
            if result["has_more"]:
                result.update(next_key="before:" + rows[19]["id"].hex,
                              scope="本页只列 20 份，仍有更早导入的工作簿。继续列举时将 next_key 原样传给 source 的 key。")
        else:
            try:
                source = imports.filter(pk=UUID(key)).first()
            except ValueError:
                candidates = list(imports.filter(display_name=key).order_by("-created_at", "-pk")[:6])
                if len(candidates) > 1:
                    return JsonResponse({**result, "status": "ambiguous", "has_more": len(candidates) > 5,
                        "scope": "同名工作簿最多列出最近 5 份，请先按导入时间确认，再用对应 id 读取。",
                        "files": [{"id": item.pk, "display_name": item.display_name, "created_at": item.created_at}
                                  for item in candidates[:5]]})
                source = candidates[0] if len(candidates) == 1 else None
            if not source:
                return JsonResponse({**result, "status": "not_found_or_ambiguous"})
            index, row, col = (args.get(k, "1") for k in ("sheet", "row", "column"))
            if not all(re.fullmatch("[1-9][0-9]{0,6}", x) for x in (index, row, col)):
                return JsonResponse({"ok": False}, status=400)
            index, row, col = int(index), int(row), int(col)
            if index > 99 or row > 1048576 or col > 16384:
                return JsonResponse({"ok": False}, status=400)
            snapshot = source.source.snapshots.filter(status="ready").first()
            if not snapshot:
                return JsonResponse({**result, "status": "sheet_unavailable"})
            sheets = list(snapshot.sheets.order_by("sheet_index").values_list("sheet_index", flat=True))
            result.update(file=source.display_name, key=source.pk, sheet_count=len(sheets))
            if index not in sheets:
                return JsonResponse({**result, "status": "sheet_unavailable", "available": sheets[:99]})
            # A ready snapshot can outlive its private original. Apply the same
            # integrity check as exact cell search before citing this window.
            try:
                with workbooks.open_source(source.source_id):
                    pass
            except (ValidationError, OSError):
                return JsonResponse({"ok": False}, status=503)

            from openpyxl.utils.cell import get_column_letter, range_boundaries

            columns = [get_column_letter(i) for i in range(col, min(16385, col + 8))]
            notes = {}
            sheet, grid, cells = workbooks.workbook_cells(snapshot, index, columns,
                range(row, min(row + 10, 1048577)), cell_notes=notes)
            result.update(sheet=sheet.title, sheet_index=index, cells=cells, cell_notes=notes,
                          window=f"{grid[0][0]}:{grid[-1][-1]}", dimensions=sheet.dimensions,
                          scope="只读到 window 范围。dimensions 是页签范围，空块不代表结束。"
                                "继续读取时沿用 key 和页签编号，向下改 row，向右改 column。")
            if "公式，未取计算结果" in notes.values():
                result["scope"] += ("cell_notes 注明“公式，未取计算结果”时，cells 中的“公式”只是标记，"
                                    "未提供公式表达式或计算结果，不能据此确定金额。")
            try:
                _, _, end_col, end_row = range_boundaries(sheet.dimensions or "")
            except ValueError:
                end_col = end_row = None
            if end_row and row + 10 <= min(end_row, 1048576):
                result["next_row"] = row + 10
            if end_col and col + 8 <= min(end_col, 16384):
                result["next_column"] = col + 8
            result["next_sheet"] = next((s for s in sheets if index < s <= 99), None)
    elif kind == "inbox" and args.get("role") in ("delivery", "center"):
        # Incoming mail is strictly local, including summaries and counts.
        runs = DotRun.objects.filter(rule__owner=user, rule__role=args["role"], rule__kind="daily")
        now = timezone.now()
        today = timezone.localdate(now).isoformat()
        cutoff = now - ACK_TIMEOUT
        result["scope"] = (
            "仅查当前助手的定时任务投递记录。recent 是最近最多 10 条投递记录，"
            "queued 仅表示已加入助手队列，不代表已完成。助手是否已读取或执行仍待核对。expired 表示已过期，不再补发。"
            "pending 只统计今天已启用规则中等待投递或可手动重试的记录，sending 仍在等确认，请勿重复执行。needs_check 只统计超时或结果不确定的记录。"
            "不含任务内容、计划清单或无法验证归属的旧版任务箱。"
        )
        result["execution_status"] = (
            "执行结果未知。仅凭投递记录无法定位会话或判断任务是否做完。请到指定助手的会话中人工核对。"
            "同名任务或多次投递不能按标题、消息或时间配对。若已确认本次的计划编号和记录编号，"
            "请在运行记录中核对两者。无法唯一确认时，执行结果仍然未知。"
        )
        result["pending"] = runs.filter(rule__enabled=True, event=today, status__in=("pending", "not_sent")).count()
        result["needs_check"] = runs.filter(
            Q(status="unconfirmed") |
            (Q(status="sending") & (Q(claimed__isnull=True) | Q(claimed__lt=cutoff)))
        ).count()
        recent = list(runs.order_by("-created", "-pk").values("created", "status", "event", "claimed")[:10])
        for item in recent:
            event, claimed = item.pop("event"), item.pop("claimed")
            if event < today and item["status"] in ("pending", "not_sent"):
                item["status"] = "expired"
            elif item["status"] == "sending" and (not claimed or claimed < cutoff):
                item["status"] = "unconfirmed"
        result["recent"] = recent
    elif kind == "sku" and key:
        result["scope"] = "当前老板的 SKU 台账，仅匹配完整款号。"
        result["item"] = OwnerSku.objects.filter(owner=user, sku=key).values(
            "sku", "name", "series", "material", "size", "active").first()
    elif kind == "customer" and key:
        match = Q(customer__display_name__iexact=key) | Q(details__display_name__iexact=key)
        try:
            _, normalized = normalize_party_text(key)
        except CustomerError:
            return JsonResponse({"ok": False}, status=400)
        match |= Q(details__normalized_name=normalized)
        if caps["customer_alias_data"]:
            match |= Q(customer_id__in=_alias_matches(normalized, exact=True))
        matches = list(OwnerCustomerProfile.objects.filter(
            match, owner=user, archived=False, customer__merged_into__isnull=True
        ).values("customer__display_name", "grade", "status")[:2])
        result["scope"] = "仅查本人未归档的当前档案，按完整公司名、本人显示名称或已确认别名匹配。"
        if len(matches) > 1:
            result.update(status="ambiguous", profiles=[],
                          message="有多个同名档案，请先在客户页核对主体，不能混用等级和状态。")
        else:
            result["profiles"] = matches
    elif kind in ("order", "delivery", "overview"):
        result["scope"] = "当前老板的业务单，不含仅导入而尚未建单的来源资料。"
        orders = TradeOrder.objects.filter(owner=user)
        if kind == "order" and not key:
            return JsonResponse({"ok": False}, status=400)
        rows = _orders_page(orders, kind, key, result, user.pk)
        if rows is None:
            return JsonResponse({**result, "status": "invalid_page",
                                 "message": "翻页编号不可用，请从第一页重新读取。"})
        if kind == "order":
            # Only private field mappings carry the account of the person making the selection.
            # Counting a shared raw workbook hash could reveal another owner's interpretation.
            result["source_matches"] = {
                "production_instruction": WorkbookProductionCandidate.objects.filter(
                    mapping__workbook__owner=user, mapping__candidate_type="production_instruction",
                    typed_payload__fields__source_order_reference__0__state="present",
                    typed_payload__fields__source_order_reference__0__value=key).count(),
                "commercial_source": WorkbookPlanSourceCandidate.objects.filter(
                    mapping__workbook__owner=user, mapping__candidate_type="commercial_source",
                    typed_payload__fields__document_reference__0__state="present",
                    typed_payload__fields__document_reference__0__value=key).count(),
            }
            result["scope"] = "本人业务单按完整单号查询。另列本人导入后提取的同号候选记录数，含历史版本，不代表已确认或已关联，不含外部 ERP。"
            if caps["customer_insights"]:
                result["scope"] += "客户简称取自原单，不能据此判断当前关联档案、收货人或发票抬头。"
        for order in rows:
            state = trade_logic.state(order)
            item = {"number": order.number, "due": order.due, "phase": state["phase"],
                    "shipment": state["shipment"], "released": state["released"],
                    "delivery_decision": delivery_status(order, state["groups"]),
                    "quote_reference": bool(order.quote_revision_id and order.quote_tier)}
            if kind == "order":
                if caps["customer_insights"]:
                    item["customer"] = order.customer
                item["progress"] = {"styles": len(state["items"]), "materials": len(state["materials"]),
                                    "instructions_checked": state["approved"], "scheduled_steps": len(state["plans"]),
                                    "packed_styles": len(state["packs"]), "ready_to_ship": state["ready"]}
            result["orders"].append(item)
        if kind == "delivery":
            result["scope"] = ("本人业务单的出运与放单进度。pending_release 统计匹配范围内尚未登记放单的业务单，未出运和已出运的都计入。按单号查询时只统计该单。"
                               "与助手消息箱分开统计。")
        result["scope"] += ("total 为匹配的业务单总数（单）。shipment 为出运状态。"
                            "released 表示放单登记状态，true 为已登记放单，false 为未放单。"
                            "due 是预计日期。delivery_decision 表示内部交期方案，proposed 仅有预计日期，confirmed 负责人已确认，"
                            "withdrawn 已撤回，review 须重新核对。quote_reference 仅指有建单报价引用。"
                            "这些记录和助手回执均不能证明已发报价、对外承诺交期或实际放单。")
    else:
        return JsonResponse({"ok": False}, status=400)
    # Keep dense multilingual previews below the desktop tool's transport limit.
    return JsonResponse(result, json_dumps_params={"ensure_ascii": False})
