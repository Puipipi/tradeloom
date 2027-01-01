"""Month-end handoff from the owner's order records. No external delivery."""
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from io import BytesIO
import re

from django.core.exceptions import ValidationError
from django.http import HttpResponse, HttpResponseBadRequest

from .models import TradeStep
from .trade_logic import check_expense, show
from .trade_payment_check import valid_payment
from .trade_wages import rate_values


@dataclass
class _ExpenseGroup:
    count: int = 0
    paid: Decimal = Decimal(0)
    missing: int = 0
    without_budget: Decimal = Decimal(0)
    budget: Decimal = Decimal(0)

    def record(self, amount, budget):
        self.count += 1
        self.paid += amount
        if budget is None:
            self.missing += 1
            self.without_budget += amount
        else:
            self.budget += budget

    def comparison(self):
        if self.missing == self.count:
            return None, None, None, "均未填"
        comparable = self.paid - self.without_budget
        return comparable, self.budget, comparable - self.budget, "部分已填" if self.missing else "全部已填"


def month_book(user, month, *, include_rates=False, evidence=None, prepare=None):
    if not re.fullmatch(r"(?:20[0-9]{2}|2100)-(?:0[1-9]|1[0-2])", month):
        return HttpResponseBadRequest("请选择要导出的记账月份。")
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter, quote_sheetname
    from openpyxl.worksheet.hyperlink import Hyperlink

    book = Workbook()
    book.remove(book.active)
    row_counts = defaultdict(int)

    def rows(query):
        return query.iterator() if evidence is None else evidence.bounded(query)

    def append(sheet, *values):
        # Strings are untrusted source text, including references beginning with '='.
        row_counts[sheet.title] += 1
        row = row_counts[sheet.title]
        for col, value in enumerate(values, 1):
            cell = sheet.cell(row, col)
            if isinstance(value, str):
                cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
                cell.data_type = "s"
            else:
                cell.value = value
            if row == 1:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="20455F")
                sheet.column_dimensions[get_column_letter(col)].width = max(17, len(value)*2 + 6)

    def table(name, titles):
        ws = book.create_sheet(name)
        ws.freeze_panes = "A2"
        append(ws, *titles.split())
        return ws

    totals = table("按币种汇总", "记账月份 币种 客户到账 客户退款 实际支出 收支净额")
    ledger = table("收支流水", "日期 订单号 币种 方向 金额 流水或凭证号 费用类别 柜号 本笔预算 用途 分项说明 凭证位置")
    hours = table("报工工时", "日期 订单号 工序编号 记录人或班组 投入总人时 合格件数 不良件数")
    wages = table("工资及装柜劳务", "日期 订单号 币种 类别 已付金额 流水或凭证号 分项说明")
    shipment = table("出运凭证索引", "日期 订单号 进度 订舱或报关或提单号 核对依据")
    if include_rates:
        calculated = table("工钱核对", "生产日期 订单号 日报编号 工序编号 记录人 状态 核对对象 班次 计价方式 计价数量 单价元 核算元 计价记录编号")
        by_person = table("按人或班组汇总", "生产月份 核对对象 已核算日报数 计时元 计件元 合计元")
        rates, amounts_by_name = {}, defaultdict(lambda: [0, Decimal(0), Decimal(0)])
        # Use the report's production month even when the rate was corrected later.
        from django.db.models import TextField
        from django.db.models.fields.json import KT
        from django.db.models.functions import Cast

        reports = (TradeStep.objects.filter(order__owner=user, kind="report", details__day__startswith=month + "-")
                   .order_by().values_list(Cast("pk", TextField()), flat=True))
        prices = (TradeStep.objects.filter(order__owner=user, kind="work_rate")
                  .alias(report_key=Cast(KT("details__report_id"), TextField()))
                  .filter(report_key__in=reports).order_by("pk"))
        for order_id, pk, rate in rows(prices.values_list("order_id", "pk", "details")):
            rates[order_id, str(rate["report_id"])] = pk, rate
    sums = defaultdict(lambda: defaultdict(Decimal))
    expenses = defaultdict(_ExpenseGroup)
    checks = []
    reviewed_shipments = set()

    def review(source, day, number, issue, currency=None, scope="资料缺项"):
        checks.append((month, scope, issue, day, number, source.title, row_counts[source.title], currency))

    def check_fields(source, data, number, fields, currency=None):
        missing = [label for key, label in fields if not str(data.get(key) or "").strip()]
        if missing:
            review(source, data["day"], number, "未填" + "、".join(missing), currency)

    records = (TradeStep.objects.filter(order__owner=user, kind__in=["payment", "report", "ship"],
                                        details__day__startswith=month + "-")
               .order_by("details__day", "order__number", "pk")
               .values_list("kind", "order__number", "order__currency", "details", "order_id", "pk"))
    for kind, number, currency, d, order_id, pk in rows(records):
        if evidence is not None and kind in ("payment", "ship"):
            source = ledger if kind == "payment" else shipment
            evidence.record(source.title, row_counts[source.title] + 1, order_id, kind, d, pk, currency=currency)
        if kind == "report":
            append(hours, d["day"], number, d["plan"], d["operator"], Decimal(d["hours"]), d["good"], d["bad"])
            if include_rates:
                base = (d["day"], number, str(pk), d["plan"], d["operator"])
                match = rates.get((order_id, str(pk)))
                values = rate_values(match[1]) if match else None
                if values is None:
                    append(calculated, *base, "待核对")
                    issue = "最新工价记录不完整，请核对" if match else "日报尚未核对工价"
                    review(calculated, d["day"], number, issue, "CNY")
                else:
                    rate_id, rate = match
                    quantity, wage_rate, amount = values
                    append(calculated, *base, "已核算", rate["payee"], rate["shift"], rate["method"],
                           quantity, wage_rate, amount, str(rate_id))
                    if not str(rate.get("evidence") or "").strip():
                        review(calculated, d["day"], number, "未填工价核对依据", "CNY")
                    totals_for_name = amounts_by_name[rate["payee"]]
                    totals_for_name[0] += 1
                    totals_for_name[1 if rate["method"] == "按人时" else 2] += amount
        elif kind == "ship":
            append(shipment, d["day"], number, d["stage"], d.get("ref"), d.get("note"))
            check_fields(shipment, d, number, [("ref", "单号（订舱、报关或提单）"), ("note", "核对依据")])
            if d["stage"] in ("已报关", "已出运", "已交提单副本") and order_id not in reviewed_shipments:
                reviewed_shipments.add(order_id)
                review(shipment, d["day"], number, "请核对报关单据和适用的税务资料原件。出运进度不能证明资料齐全。",
                       scope="人工核对")
        else:
            if not valid_payment(d):
                totals.cell(1, 6, "收支净额（仅含有效流水）")
                totals.column_dimensions["F"].width = 32
                # Keep the original ledger row and evidence index, with the amount as source text.
                append(ledger, d["day"], number, currency, str(d.get("direction", "")), str(d.get("amount", "")),
                       d.get("ref"), d.get("expense_type"), d.get("container_no"), d.get("expense_budget"),
                       d.get("note"), d.get("expense_lines"), d.get("evidence"))
                review(ledger, d["day"], number, "记账日、方向或金额待核对，未计入汇总。", currency, "人工核对")
                continue
            amount = Decimal(str(d["amount"]))
            sums[currency][d["direction"]] += amount
            category = d.get("expense_type", "")
            budget = d.get("expense_budget")
            budget = Decimal(str(budget)) if budget not in (None, "") else None
            append(ledger, d["day"], number, currency, d["direction"], amount, d.get("ref"), category,
                   d.get("container_no"), budget,
                   d.get("note"), d.get("expense_lines"), d.get("evidence"))
            fields = [("ref", "流水或凭证号"), ("note", "用途和核对依据")]
            if d["direction"] == "实际支出":
                fields.append(("evidence", "凭证位置"))
                if category == "货代" and d.get("expense_lines"):
                    # Apply the existing split check to a temporary copy, never to the ledger.
                    try:
                        check_expense({"direction": d["direction"], "amount": amount,
                                       "expense_lines": str(d["expense_lines"])})
                    except ValidationError as error:
                        issue = f"货代分项待核对。本笔登记金额 {show(amount)}。{error.messages[0]}"
                        review(ledger, d["day"], number, issue, currency, "人工核对")
                # One payment per voucher, even if its note lists multiple workers.
                expenses[currency, category or "未分类"].record(amount, budget)
                if category in ("工资", "装柜劳务"):
                    fields.append(("expense_lines", category + "分项"))
                    append(wages, d["day"], number, currency, category, amount, d.get("ref"), d.get("expense_lines"))
            check_fields(ledger, d, number, fields, currency)
    for currency, amounts in sorted(sums.items()):
        received, returned, paid = (amounts[k] for k in ("客户到账", "客户退款", "实际支出"))
        append(totals, month, currency, received, returned, paid, received - returned - paid)
    if include_rates:
        for name, (count, timed, piece) in sorted(amounts_by_name.items()):
            append(by_person, month, name, count, timed, piece, timed + piece)
    for ws in book:
        ws.auto_filter.ref = ws.dimensions
    notes = table("核对说明", "月份 范围 核对事项 日期 订单号 来源表 原始行号 币种")
    notes.column_dimensions["C"].width = 82
    notes.column_dimensions["E"].width = 28
    notes.column_dimensions["F"].width = 22
    append(notes, month, "收支净额", "按实际记账日分币种统计，未换汇。净额不能当作订单利润。")
    append(notes, month, "工资及装柜劳务", "仅列已分类的实付流水，已计入支出。报工人时不能直接当作应发工资。")
    if include_rates:
        append(notes, month, "工钱核对", "按生产日期取每份日报最新工价，人民币。按核对对象全名跨单汇总，请留意同名人员。未核对的不计入，核算额未计入实际支出。")
    append(notes, month, "凭证", "按编号和位置找原件，文件未附在表中。对外提供前请核对人名、备注和凭证位置。")
    append(notes, month, "支出预算核对", "末表按币种和费用类别汇总收支流水中的实际支出。分项和劳务不重复计入。")
    append(notes, month, "可比差额", "仅比较已填预算的流水。实付减预算，正数表示超支。预算填零也参与比较。")
    append(notes, month, "未填预算", "全部实付包含未填预算的支出。整组均未填时，可比实付、预算和差额留空。")
    if not expenses:
        append(notes, month, "支出预算核对", "本月没有实际支出记录。")
    append(notes, month, "交接提示", "按范围筛选资料缺项或人工核对。缺项含选填项，点击原始行号可跳到来源表，位置以导出时为准。来源表排序后，请回到未排序的副本核对。")
    for check in checks:
        append(notes, *check)
        # Only generated sheet titles and original row numbers. Keep the cell numeric.
        source, number = check[5:7]
        cell = notes.cell(row_counts[notes.title], 7)
        cell.hyperlink = Hyperlink(ref=cell.coordinate, location=f"{quote_sheetname(source)}!A{number}")
        cell.style = "Hyperlink"
    notes.auto_filter.ref = notes.dimensions
    # Append after all existing sheets to keep their positions and columns stable.
    comparison = table("支出预算核对",
                       "记账月份 币种 费用类别 支出笔数 全部实付 未填预算笔数 未填预算实付 可比实付 已填预算 可比差额（实付减预算） 预算填写情况")
    comparison.freeze_panes = "D2"
    money_columns = (5, 7, 8, 9, 10)
    for column in money_columns:
        dimension = comparison.column_dimensions[get_column_letter(column)]
        dimension.width = max(dimension.width, 22)
    for row, ((currency, category), group) in enumerate(sorted(expenses.items()), start=2):
        append(comparison, month, currency, category, group.count, group.paid, group.missing,
               group.without_budget, *group.comparison())
        for column in money_columns:
            comparison.cell(row, column).number_format = "#,##0.00####"
    comparison.auto_filter.ref = comparison.dimensions
    if prepare is not None:
        prepare(book)
    out = BytesIO()
    book.save(out)
    response = HttpResponse(out.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="tradeloom-{month}.xlsx"'
    response["Cache-Control"] = "private, no-store"
    return response
