"""Local-only accountant handoff using the existing monthly postings and filing rules."""
from collections import defaultdict
from copy import copy
from decimal import Decimal
from tempfile import SpooledTemporaryFile

from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.http import FileResponse, HttpResponseBadRequest

from .models import TradeOrder
from .policy import can_view_business_workflows
from .trade_accountant_manifest import HandoffManifest, InvalidPackage
from .trade_month import month_book
from .trade_month_evidence import MonthEvidence, PackLimit
from .trade_payment_check import valid_payment


# Only these internal columns are eligible for the owner's local handoff.
BASE_COLUMNS = {
    "按币种汇总": "记账月份 币种 客户到账 客户退款 实际支出 收支净额",
    "收支流水": "日期 订单号 币种 方向 金额 流水或凭证号 费用类别",
    "报工工时": "日期 订单号 工序编号 记录人或班组 投入总人时 合格件数 不良件数",
    "工资及装柜劳务": "日期 订单号 币种 类别 已付金额 流水或凭证号",
    "出运凭证索引": "日期 订单号 进度 订舱或报关或提单号",
    "核对说明": "月份 范围 核对事项 日期 订单号 来源表 原始行号 币种",
}
PERSONNEL_COLUMNS = {
    "工钱核对": "生产日期 订单号 日报编号 工序编号 记录人 状态 核对对象 班次 计价方式 计价数量 单价元 核算元 计价记录编号",
    "按人或班组汇总": "生产月份 核对对象 已核算日报数 计时元 计件元 合计元",
}


def _finance_state():
    # Deployments without the independent review feature still have recorded cash.
    try:
        from .trade_reconciliation import finance_state
    except ModuleNotFoundError as exc:
        if exc.name != __package__ + ".trade_reconciliation":
            raise
        return None
    return finance_state


def _same_posting(item, data, currency):
    return (item["direction"] == data["direction"] and item["currency"] == currency
            and item["ref"] == data.get("ref") and str(item["day"]) == data["day"]
            and item["amount"] == Decimal(str(data["amount"])))


class AccountantPack(MonthEvidence):
    def __init__(self, owner, month, rates):
        super().__init__(owner, month)
        self.manifest = HandoffManifest(month, rates)
        self.payments = defaultdict(dict)
        self.status = {}

    def record(self, sheet, row, order_id, kind, data, step_id, *, currency=None):
        super().record(sheet, row, order_id, kind, data, step_id, currency=currency)
        self.manifest.source(step_id, sheet, row)
        if kind == "payment":
            self.status[row] = "未计入汇总"
            if valid_payment(data):
                self.payments[order_id][step_id] = row, data, currency
                self.status[row] = "未取得核销依据"

    def _review(self):
        lookup = _finance_state()
        if lookup is None or not self.payments:
            return
        orders = TradeOrder.objects.filter(owner=self.owner, pk__in=self.payments)
        for order in orders.iterator():
            state = lookup(order, user=self.owner)
            if state["order_id"] != str(order.pk) or state["revision"] != order.revision:
                continue
            indexed = defaultdict(list)
            for item in state["payments"]:
                indexed[item["id"]].append(item)
            for pk, (row, data, currency) in self.payments[order.pk].items():
                matches = indexed[pk]
                if len(matches) == 1 and _same_posting(matches[0], data, currency):
                    item = matches[0]
                    self.status[row] = "已核对" if item["verified"] is True and not item["issue"] else "待核对"

    def prepare(self, book):
        """Keep the generated row order and internal source links. Drop private cells before serialization."""
        self._review()
        rates = self.manifest.rates
        # Never pass new sheets or appended internal columns through by default.
        schema = BASE_COLUMNS.copy()
        if rates:
            schema.update(PERSONNEL_COLUMNS)
            schema["工资及装柜劳务"] += " 分项说明"
        if set(schema) - set(book.sheetnames):
            raise InvalidPackage
        for sheet in list(book):
            if sheet.title not in schema:
                book.remove(sheet)
                continue
            expected = schema[sheet.title].split()
            width = len(expected)
            headers = [cell.value for cell in sheet[1][:width]]
            if sheet.title == "按币种汇总" and headers[-1] == "收支净额（仅含有效流水）":
                headers[-1] = "收支净额"
            if headers != expected:
                raise InvalidPackage
            if sheet.max_column > width:
                sheet.delete_cols(width+1, sheet.max_column-width)
            if sheet.title == "报工工时" and not rates:
                for row in sheet.iter_rows(min_row=2, min_col=4, max_col=4):
                    row[0].value = None
            if sheet.title == "收支流水":
                sheet.cell(1, 8).value = "当前核对状态"
                sheet["H1"].font = copy(sheet["G1"].font)
                sheet["H1"].fill = copy(sheet["G1"].fill)
                sheet.column_dimensions["H"].width = 22
                for row, status in self.status.items():
                    sheet.cell(row, 8).value = status
            if sheet.title == "核对说明":
                # Preserve every missing-field and review warning and its original hyperlink.
                guidance = {
                    "凭证": "凭证编号按原记录列示。原件归属和缺件原因见压缩包 index.txt。",
                    "支出预算核对": "省略内部预算、原件路径和备注。资料缺项按原登记检查。",
                    "可比差额": "当前核对状态按导出时可用的逐笔核对记录列示，不影响按记账日汇总。",
                    "未填预算": "已核对仅表示内部核对，不代表银行确认或整单结清。",
                }
                for row in sheet.iter_rows(min_row=2):
                    scope = row[1].value
                    if scope in guidance:
                        row[1].value = "代账包"
                        if row[2].value != "本月没有实际支出记录。":
                            row[2].value = guidance[scope]
                    elif scope == "资料缺项":
                        self.manifest.missing_fields += 1
                    elif scope == "人工核对":
                        self.manifest.review_rows += 1
            sheet.auto_filter.ref = sheet.dimensions
            self.manifest.sheets[sheet.title] = sheet.max_row - 1
        self.manifest.excluded = sum(status == "未计入汇总" for status in self.status.values())
        if rates:
            self.manifest.pending_rates = sum(row[0] != "已核算" for row in book["工钱核对"].iter_rows(
                min_row=2, min_col=6, max_col=6, values_only=True))


def accountant_export(request):
    # Entry is the verified shipping page, with the same owner-only policy and CSRF guard.
    if not can_view_business_workflows(request.user):
        raise PermissionDenied
    data = request.POST
    if (request.method != "POST" or request.GET or request.FILES
            or set(data) - {"csrfmiddlewaretoken", "action", "month", "include_rates"}
            or data.getlist("action") != ["month_accountant"] or len(data.getlist("month")) != 1
            or data.getlist("include_rates") not in ([], ["on"])):
        return HttpResponseBadRequest("请从按月导出重新选择一个月份和代账包选项。")
    month = data["month"]
    pack = AccountantPack(request.user, month, "include_rates" in data)
    output = SpooledTemporaryFile(max_size=2 * 1024**2)
    try:
        # One snapshot for postings, later revisions of rates and linked originals.
        snapshot = connection.vendor == "postgresql" and not connection.in_atomic_block
        with transaction.atomic():
            if snapshot:
                with connection.cursor() as cursor:
                    cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            book = month_book(request.user, month, include_rates=pack.manifest.rates,
                              evidence=pack, prepare=pack.prepare)
            if book.status_code != 200:
                output.close()
                return book
            pack.write(output, book.content, handoff=pack.manifest)
        pack.manifest.validate(output)
        output.seek(0)
        response = FileResponse(output, as_attachment=True, content_type="application/zip",
                                filename=f"tradeloom-accountant-{month}.zip")
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response
    except PackLimit:
        output.close()
        return HttpResponseBadRequest("代账包超出限制（每类查询 5000 条、原件 128 份、整包 48 MB）。请分单核对。")
    except InvalidPackage:
        output.close()
        return HttpResponseBadRequest("代账包复核未通过，未提供文件。请核对原件和月度记录后重试。")
    except Exception:
        output.close()
        raise
