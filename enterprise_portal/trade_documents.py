"""Review incoming paperwork in its order. Confirmation never posts cash or inventory."""
from datetime import date
from decimal import Decimal, InvalidOperation
import re

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import redirect, render

from .models import TradeOrder, TradeStep
from .policy import can_view_business_workflows
from .trade_logic import state, require
from .trade_sheets import workbook_rows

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


def read_rows(kind, upload, pasted):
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
    return records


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


def review_list(order, snapshot, kind):
    decisions = {row.details["source"]: row for row in snapshot["groups"]["paper_check"]}
    result = []
    for draft in reversed(snapshot["groups"]["paper"]):
        data = draft.details
        if data["kind"] != kind:
            continue
        check = decisions.get(draft.pk)
        info = check.details["snapshot"] if check else inspect_line(order, snapshot, kind, data["row"])
        result.append(dict(info, pk=draft.pk, batch=data["batch"], line=data["row"]["line"],
                           status=check.details["status"] if check else "", recorded=check.created if check else None))
    return result


def apply(request, order, kind):
    post = request.POST
    action = post.get("action")
    if action == "read":
        batch = post.get("batch", "").strip()
        require("\x00" not in batch and 0 < len(batch) <= 60, "请给这张来源表一个可区分的编号，例如采购单号。")
        rows = read_rows(kind, request.FILES.get("sheet"), post.get("pasted", ""))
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
            for row in rows:
                TradeStep.objects.create(order=current, actor=request.user, kind="paper",
                    details={"kind": kind, "batch": batch, "row": row})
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


def documents(request, order):
    kind = request.GET.get("kind", "purchase")
    if kind not in KINDS:
        raise PermissionDenied
    context = dict(order=order, kind=kind, kinds=KINDS.items(), stock=kind in STOCK, label=KINDS[kind])
    if request.method == "POST":
        try:
            apply(request, order, kind)
            return redirect(f"{request.path}?order={order.pk}&tab=documents&kind={kind}")
        except ValidationError as exc:
            context["warning"] = " ".join(exc.messages)
            context["batch"] = request.POST.get("batch","")[:60]
            context["pasted"] = request.POST.get("pasted","")[:96000]
    papers = review_list(order, state(order), kind)
    pending = [p for p in papers if not p["status"]]
    checked = [p for p in papers if p["status"]]
    context.update(pending=pending, checked=checked, count=sum(bool(p["issues"]) for p in pending))
    return render(request, "enterprise_portal/trade_documents.html", context)
