"""Review incoming paperwork in its order. Confirmation never posts cash or inventory."""
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation
import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import redirect, render

from .models import OrderAttachment, TradeOrder, TradeStep
from .policy import can_view_business_workflows
from .trade_logic import state, require, show
from .trade_sheets import workbook_rows
from .trade_payment_check import valid_payment

KINDS = {"purchase": "采购计划", "receipt": "入库记录", "shipment": "出货单", "payment": "回款单"}
STOCK = {"purchase", "receipt"}
COLUMNS = {
    "material": ("物料编号", "物料", "物料名称", "材料编号", "material"),
    "quantity": ("数量", "采购量", "实收数量", "采购数量", "入库数量", "quantity"),
    "unit": ("单位", "采购单位", "unit"),
    "reference": ("单据号", "单号", "凭证号", "银行流水号", "出货单号", "提单号", "reference"),
    "amount": ("金额", "出货金额", "回款金额", "amount"),
    "currency": ("币种", "货币", "currency"),
    "day": ("日期", "计划到货日", "到货日", "入库日期", "出货日期", "回款日期", "date"),
}


def read_rows(kind, upload, pasted, *, with_blanks=False):
    require(bool(upload) != bool(pasted.strip()), "请选择一张表，或者粘贴带列名的内容，二者选一。")
    if upload:
        rows = workbook_rows(upload, strict=True)
    else:
        require(len(pasted) <= 96000, "粘贴内容较长，请分批核对。")
        rows = [line.split("\t") for line in pasted.splitlines()]
    require(rows, "没有读到数据，请检查第一张表。")
    header = [str(v or "").strip().lower() for v in rows[0]]
    fields = ("material", "quantity", "unit", "day") if kind in STOCK else ("reference", "amount", "currency", "day")
    positions = {}
    for field in fields:
        match = [i for i, name in enumerate(header) if name in COLUMNS[field]]
        require(len(match) <= 1, f"有多列{COLUMNS[field][0]}，请只保留一列。")
        if match:
            positions[field] = match[0]
    required = ["quantity"] if kind in STOCK else ["amount", "currency"]
    for field in required:
        require(field in positions, f"第一行没有找到「{COLUMNS[field][0]}」列，请连同列名一起复制。")
    records = []
    for line, row in enumerate(rows[1:], 2):
        if not any(value is not None and str(value).strip() for value in row):
            continue
        values = {}
        for field, pos in positions.items():
            value = row[pos] if pos < len(row) else None
            if isinstance(value, date):
                value = value.strftime("%Y-%m-%d")
            text = "" if value is None else str(value).strip()
            require("\x00" not in text, f"第 {line} 行含无法读取的字符，请清理后再试。")
            require(len(text) <= 120, f"第 {line} 行的{COLUMNS[field][0]}过长，请核实列名。")
            values[field] = text
        records.append(dict(values, line=line))
        require(len(records) <= 200, "一次最多核对 200 条明细，请拆成几张表。")
    require(records, "表里只有列名，请加上要核对的明细。")
    return (records, len(rows) - 1 - len(records)) if with_blanks else records


def inspect_line(order, snapshot, kind, row):
    issues = []
    stock = kind in STOCK
    raw = row.get("quantity" if stock else "amount", "")
    try:
        if not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,6})?", raw) or Decimal(raw) <= 0:
            raise InvalidOperation
    except InvalidOperation:
        issues.append(("数量" if stock else "金额") + "须为正数，最多六位小数")
    if row.get("day"):
        try:
            if date.fromisoformat(row["day"]).isoformat() != row["day"]:
                raise ValueError
        except ValueError:
            issues.append("日期请用年-月-日")
    result = {"issues": issues, "value": raw, "ref": row.get("material" if stock else "reference", ""),
              "unit": row.get("unit" if stock else "currency", ""), "day": row.get("day", "")}
    if stock:
        value = result["ref"]
        materials = snapshot["materials"]
        options = [code for code, m in materials.items() if value and value in (code, m.details["name"])]
        if not value:
            issues.append("缺物料编号，请核对原表")
        elif len(options) != 1:
            issues.append("本单找不到唯一物料，请核对备料表和编号")
        else:
            code = options[0]
            material = materials[code]
            result.update(code=code, name=material.details["name"], matched=material.pk)
            if result["unit"] and result["unit"] != material.details["unit"]:
                issues.append("单位不一致，备料表使用" + material.details["unit"])
    else:
        if not result["ref"]:
            issues.append("请补单据号或凭证号")
        if result["unit"].upper() != order.currency:
            issues.append("请核对本单币种 " + order.currency)
    return result


def reconcile_receipts(papers, payments):
    """Overlay current ledger evidence without rewriting prior paper confirmations."""
    by_ref = {}
    for step in payments:
        ref = step.details.get("ref") if isinstance(step.details, dict) else None
        if isinstance(ref, str) and ref.strip():
            by_ref.setdefault(ref.strip().casefold(), []).append(step)
    checked = {p["ref"].casefold() for p in papers if p["status"] == "已核对"}
    for paper in papers:
        if not paper["ref"] or paper["status"] == "已跳过":
            continue
        # Confirmation snapshots are immutable. Refresh only the displayed match.
        paper.pop("payment_id", None)
        key = paper["ref"].strip().casefold()
        if not paper["status"] and key in checked:
            paper["issues"].append("同一单据号已核对，请勿重复确认")
            continue
        matches = by_ref.get(key)
        if not matches:
            paper["comparison"] = "尚未找到本单同号流水，仅核原件，不代表已到账"
            continue
        if len(matches) != 1 or not valid_payment(matches[0].details):
            paper["issues"].append("本单有多条同号流水，请先核实编号" if len(matches) != 1
                                   else "同号流水缺少有效的记账日、方向或金额")
            paper["comparison"] = "无法核实到账，请复查"
            continue
        match = matches[0]
        entry = match.details
        differences = []
        if entry["direction"] != "客户到账":
            differences.append("同号流水为" + entry["direction"])
        if not re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,6})?", paper["value"]) or Decimal(paper["value"]) != Decimal(str(entry["amount"])):
            differences.append("同号流水金额为 " + str(entry["amount"]))
        if paper["day"] and paper["day"] != entry["day"]:
            differences.append("同号流水日期为 " + entry["day"])
        if differences:
            paper["issues"].extend(differences)
            paper["comparison"] = "与已登记流水不符，请复查"
        elif not paper["issues"]:
            paper["comparison"] = "与已登记到账一致 · " + entry["day"]
            paper["payment_id"] = match.pk


def review_list(order, snapshot, kind):
    decisions = {row.details["source"]: row for row in snapshot["groups"]["paper_check"]}
    result = []
    for draft in reversed(snapshot["groups"]["paper"]):
        data = draft.details
        if data["kind"] != kind:
            continue
        check = decisions.get(draft.pk)
        info = check.details["snapshot"] if check else inspect_line(order, snapshot, kind, data["row"])
        result.append(dict(info, issues=list(info["issues"]), pk=draft.pk, batch=data["batch"], line=data["row"]["line"],
                           status=check.details["status"] if check else "", recorded=check.created if check else None))
    if kind == "payment":
        # Include incomplete movements here: they may share a reference with a valid one.
        reconcile_receipts(result, (row for row in snapshot["rows"] if row.kind == "payment"))
    return result


def _sheets(papers):
    batches = {}
    for row in reversed(papers):
        if row["status"] != "已跳过":
            batches.setdefault(row["batch"], []).append(row)
    return {str(rows[0]["pk"]): rows for rows in batches.values()}


def _compare_lines(material, group):
    plans, receipts = group["purchase"], group["receipt"]
    rows = plans + receipts
    if not material or any(row.get("matched") != material.pk for row in rows):
        return "备料版本已变或物料未匹配，请逐行核实"
    if len(plans) > 1 or len({r["batch"] for r in receipts}) != len(receipts):
        return "同表物料重复，未合计，请逐行核实"
    unit = material.details["unit"]
    if not unit or any(row["unit"] != unit for row in rows):
        return "单位缺失或不同，未比较数量"
    if any(row["issues"] for row in rows):
        return "原表有待更正项，未比较数量"
    if not plans:
        return "采购表未匹配"
    if not receipts:
        return "入库表未匹配"
    received = sum(Decimal(row["value"]) for row in receipts)
    if len(receipts) > 1:
        group["total"] = f"{show(received)} {unit}"
    delta = received - Decimal(plans[0]["value"])
    if delta:
        return f"入库表{'多' if delta > 0 else '少'} {show(abs(delta))} {unit}"
    return ""


def stock_comparison(snapshot, purchases, receipts, query):
    """Compare selected source sheets without linking records or changing historical decisions."""
    plans, deliveries = _sheets(purchases), _sheets(receipts)
    if not plans or not deliveries:
        return None
    selected = query.getlist("plan_sheet")
    incoming = query.getlist("receipt_sheet")
    if "plan_sheet" not in query and "receipt_sheet" not in query:
        selected = list(plans) if len(plans) == 1 else []
        incoming = list(deliveries) if len(deliveries) == 1 else []
    result = dict(plans=plans, deliveries=deliveries, selected=selected, incoming=incoming)
    if (len(selected) != 1 or selected[0] not in plans or not incoming
            or len(set(incoming)) != len(incoming) or not set(incoming).issubset(deliveries)):
        return result
    grouped = {}
    for kind, rows in [("purchase", plans[selected[0]])] + [("receipt", deliveries[key]) for key in incoming]:
        for row in rows:
            # Keep unresolved references separate even if their raw names are identical.
            key = row.get("code") or row["pk"]
            group = grouped.setdefault(key, dict(code=row.get("code"), purchase=[], receipt=[]))
            group[kind].append(row)
    for group in grouped.values():
        material = snapshot["materials"].get(group["code"])
        group["warning"] = _compare_lines(material, group)
    result["lines"] = list(grouped.values())
    return result


def _coverage(expected, actual, blank):
    if expected is None:
        note = "原表行数未知，无法判断是否漏行。"
    elif expected > actual:
        note = f"少读 {expected - actual} 行，请核对原表。"
    elif expected < actual:
        note = f"多读 {actual - expected} 行，请核对原表和重复行。"
    else:
        note = "行数相符，仍须逐行核对。"
    description = f"原表预计 {expected} 行 · " if expected is not None else ""
    description += f"实读 {actual} 行 · "
    description += f"忽略空行 {blank} 行" if blank is not None else "空行数未记录"
    return dict(expected=expected, actual=actual, blank=blank, description=description,
                note=note, warn=expected != actual)


def _receipt_history(order, papers, originals):
    """Annotate the page only. A shared reference is a review cue, never a document identity."""
    groups = {}
    for row in papers:
        if row["ref"]:
            key = row["ref"].casefold()
            group = groups.setdefault(key, {"ref": row["ref"], "rows": [], "files": [], "anchor": row["pk"]})
            group["rows"].append(row)
    for step in originals:
        data = step.details
        ref = data.get("reference")
        if data.get("category") == "收付款" and isinstance(ref, str):
            group = groups.get(ref.strip().casefold())
            if group:
                group["files"].append(step)

    history = []
    available = None
    for group in groups.values():
        rows, files = group["rows"], group["files"]
        pending = [row for row in rows if not row["status"]]
        if not pending or (len(rows) == 1 and not files):
            continue
        if files and available is None:
            # Check the presence of an original without fetching file bytes.
            available = set(OrderAttachment.objects.filter(step__order=order, step__kind="attachment",
                            step__details__category="收付款").exclude(content=b"").values_list("step_id", flat=True))
        for step in files:
            step.missing_original = step.pk not in available
        amounts = {Decimal(str(row["value"])) for row in rows if str(row.get("unit") or "").upper() == order.currency
                   and re.fullmatch(r"[0-9]{1,14}(?:\.[0-9]{1,6})?", str(row.get("value")))}
        group["different"] = len(amounts) > 1
        overlap = sum(row["status"] != "已跳过" for row in rows) > 1
        for row in pending:
            row["history_anchor"] = group["anchor"]
            if overlap and row.get("payment_id"):
                row["source_overlap"] = True
                row["comparison"] = "同号待核对，请逐行区分来源，勿重复计算。"
        history.append(group)
    return history


def _source_batches(kind, snapshot, papers):
    # Include skipped lines in the original read count, even when all rows were skipped.
    metadata = {}
    for step in snapshot["groups"]["paper"]:
        data = step.details
        if data["kind"] == kind and "source_counts" in data:
            metadata[data["batch"]] = data["source_counts"]
    batches = {}
    for row in papers:
        batches.setdefault(row["batch"], []).append(row)
    result = []
    for batch, rows in batches.items():
        meta = metadata.get(batch, {})
        counts = _coverage(meta.get("expected"), len(rows), meta.get("blank"))
        active = [row for row in rows if row["status"] != "已跳过"]
        checked = sum(row["status"] == "已核对" for row in active)
        unmatched = None
        if kind == "payment":
            unmatched = sum(not row.get("payment_id") or bool(row["issues"]) or
                            bool(row.get("source_overlap")) for row in active)
        elif kind in STOCK:
            materials = snapshot["materials"]
            unmatched = sum(bool(row["issues"]) or not row.get("matched") or
                            row["matched"] != getattr(materials.get(row.get("code")), "pk", None)
                            for row in active)
        result.append(dict(counts, batch=batch, pending=len(active) - checked, checked=checked,
                           skipped=len(rows) - len(active), unmatched=unmatched))
    return result


def apply(request, order, kind, *, read_attempt=None):
    post = request.POST
    action = post.get("action")
    if action == "read":
        batch = post.get("batch", "").strip()
        require("\x00" not in batch and 0 < len(batch) <= 60, "请给这张来源表一个可区分的编号，例如采购单号。")
        count = post.get("expected_rows", "").strip()
        require(len(post.getlist("expected_rows")) <= 1 and (not count or re.fullmatch(r"[1-9][0-9]{0,8}", count)),
                "原表明细行数请只填一个正整数（最多 9 位），不知道时留空。")
        expected = int(count) if count else None
        rows, blank = read_rows(kind, request.FILES.get("sheet"), post.get("pasted", ""), with_blanks=True)
        if read_attempt is not None:
            read_attempt.update(_coverage(expected, len(rows), blank))
            read_attempt["rows"] = rows
    with transaction.atomic():
        current = TradeOrder.objects.select_for_update().get(pk=order.pk)
        if current.owner_id != request.user.pk or not can_view_business_workflows(request.user):
            raise PermissionDenied
        require(str(current.revision) == post.get("revision"), "本单有新记录，请刷新并重新核对。")
        snapshot = state(current)
        papers = review_list(current, snapshot, kind)
        if action == "read":
            require(not any(p["batch"].casefold() == batch.casefold() for p in papers),
                    "本单已读过该表号，请在下面查看。修订版请使用新的表号。")
            for index, row in enumerate(rows):
                details = {"kind": kind, "batch": batch, "row": row}
                if index == 0:
                    # Batch metadata belongs to the source, never to a review decision.
                    details["source_counts"] = {"expected": expected, "blank": blank}
                TradeStep.objects.create(order=current, actor=request.user, kind="paper", details=details)
        else:
            require(action in ("confirm", "skip"), "请用行尾按钮核对。")
            paper = next((p for p in papers if str(p["pk"]) == post.get("source")), None)
            require(paper and not paper["status"], "这条明细不存在或已经处理。")
            if action == "confirm":
                require(not paper["issues"], "有未解决的问题，请先更正。")
                if kind not in STOCK:
                    require(not any(p["ref"].casefold() == paper["ref"].casefold() and p["status"] == "已核对"
                                    for p in papers), "同一单据号已核对，请勿重复确认。")
            TradeStep.objects.create(order=current, actor=request.user, kind="paper_check", details={
                "source": paper["pk"], "status": "已核对" if action == "confirm" else "已跳过", "snapshot": paper,
            })
        current.revision += 1
        current.save(update_fields=["revision", "updated"])


def _source_reread(snapshot, kind, batch, revision, attempted):
    """Compare parsed input with its own immutable batch, never a neighbouring import."""
    result = {"revision": revision if re.fullmatch(r"[0-9]{1,20}", revision) else None}
    current = []
    for step in snapshot["groups"]["paper"]:
        data = step.details
        if data["kind"] == kind and data["batch"].casefold() == batch.casefold():
            result["batch"] = data["batch"]
            current.append(data["row"])
    if not current:
        return result

    columns = ("material", "quantity", "unit", "day") if kind in STOCK else ("reference", "amount", "currency", "day")

    def key(row):
        return tuple(row.get(field, "") for field in columns)

    def only(left, right):
        # A shifted row still matches. Each occurrence can consume just one counterpart.
        remaining = Counter(key(row) for row in right)
        for row in left:
            values = key(row)
            if remaining[values]:
                remaining[values] -= 1
            else:
                yield {"line": row["line"], "fields": [value or "未填" for value in values]}

    result.update(actual=len(current), input_only=list(only(attempted, current)),
                  current_only=list(only(current, attempted)))
    return result


def documents(request, order):
    kind = request.GET.get("kind", "purchase")
    if kind not in KINDS:
        raise PermissionDenied
    context = dict(order=order, kind=kind, kinds=KINDS.items(), stock=kind in STOCK, label=KINDS[kind])
    from .trade_evidence import FileForm, evidence_bundle, file_original, original_download
    if request.method == "GET" and "original" in request.GET:
        return original_download(request.user, order, request.GET["original"])
    filing = request.POST.get("action") == "file_original"
    form = context["file_form"] = FileForm(request.POST if filing else None, request.FILES if filing else None)
    if request.method == "POST":
        attempt = {}
        try:
            if request.POST.get("action") == "evidence":
                return evidence_bundle(request.user, order.pk, request.POST.get("revision"),
                                       originals=request.POST.get("originals") == "on",
                                       copies=request.POST.get("copies") == "on")
            base = f"{request.path}?order={order.pk}&tab=documents&kind={kind}"
            if filing:
                if form.is_valid():
                    file_original(request.user, order.pk, request.POST.get("revision"), form.cleaned_data)
                    return redirect(base+"&filed=1#originals")
            else:
                apply(request, order, kind, read_attempt=attempt)
                return redirect(base)
        except ValidationError as exc:
            context["warning"] = " ".join(exc.messages)
            context["batch"] = request.POST.get("batch","")[:60]
            context["pasted"] = request.POST.get("pasted","")[:96000]
            if request.POST.get("action") == "read":
                inputs = request.POST.getlist("expected_rows")
                context["expected_rows"] = inputs[0][:32] if len(inputs) == 1 else ""
                context["read_attempt"] = attempt
    snapshot = state(order)
    if context.get("read_attempt"):
        rows = context["read_attempt"].pop("rows")
        context["reread"] = _source_reread(
            snapshot, kind, request.POST["batch"].strip(), request.POST.get("revision", ""), rows)
    context["originals"] = list(reversed(snapshot["groups"]["attachment"]))
    papers = review_list(order, snapshot, kind)
    if kind == "payment":
        context["receipt_history"] = _receipt_history(order, papers, context["originals"])
    context["source_batches"] = _source_batches(kind, snapshot, papers)
    if kind in STOCK:
        purchases = papers if kind == "purchase" else review_list(order, snapshot, "purchase")
        receipts = papers if kind == "receipt" else review_list(order, snapshot, "receipt")
        context["comparison"] = stock_comparison(snapshot, purchases, receipts, request.GET)
    pending = [p for p in papers if not p["status"]]
    checked = [p for p in papers if p["status"]]
    context.update(pending=pending, checked=checked, count=sum(bool(p["issues"]) for p in pending))
    return render(request, "enterprise_portal/trade_documents.html", context)
