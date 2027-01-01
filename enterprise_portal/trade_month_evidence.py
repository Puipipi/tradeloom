"""Local accounting export. Only filed bytes with an unambiguous book entry can leave."""
from collections import defaultdict
from datetime import date
from decimal import Decimal
from hashlib import sha256
from tempfile import SpooledTemporaryFile
from zipfile import ZipFile

from django.db.models import Count, Q
from django.db.models.functions import Length
from django.http import FileResponse, HttpResponseBadRequest

from .models import OrderAttachment, TradeStep
from .trade_evidence import DECLARATION, MAX_BYTES
from .trade_logic import show
from .trade_month import month_book
from .trade_payment_check import valid_payment


MAX_ROWS = 5000
MAX_FILES = 128


class PackLimit(Exception):
    pass


class MonthEvidence:
    def __init__(self, owner, month):
        self.owner = owner
        self.month = month
        self.entries = []
        self.freight = {}

    @staticmethod
    def bounded(query):
        # Exhaust the capped query before raising so a server cursor cannot be
        # finalized while the next request holds the same connection lock.
        count = 0
        for row in query[:MAX_ROWS + 1].iterator(chunk_size=100):
            count += 1
            if count <= MAX_ROWS:
                yield row
        if count > MAX_ROWS:
            raise PackLimit

    def record(self, sheet, row, order_id, kind, data, step_id, *, currency=None):
        # Called by month_book in the actual sheet order, before any Excel filtering.
        source = f"{sheet} 第 {row} 行"
        ref = data.get("ref")
        reason = ""
        try:
            day = date.fromisoformat(data["day"])
            if day.isoformat() != data["day"] or not data["day"].startswith(self.month + "-"):
                raise ValueError
        except (ValueError, TypeError):
            reason = "日期无效，无法归月"
        if kind == "ship" and data["stage"] == "已报关":
            kind = "declaration"
            source += "（报关单）"
        elif not reason and kind == "ship" and data["stage"] != "已交提单副本":
            reason = "此进度不能确定提单原件，请另行核对"
        if not reason and (not isinstance(ref, str) or not ref.strip()):
            reason = "未填编号"
        key = None if reason else (order_id, kind, ref)
        self.entries.append((source, key, reason, step_id))
        if (key and kind == "payment" and data.get("direction") == "实际支出"
                and data.get("expense_type") == "货代" and valid_payment(data)
                and currency and currency.isascii() and currency.isalpha()):
            self.freight[step_id] = currency, Decimal(str(data["amount"]))

    def lookup(self):
        keys = {key for _, key, _, _ in self.entries if key}
        if not keys:
            return set(), {}
        steps = TradeStep.objects.filter(order__owner=self.owner, order_id__in={k[0] for k in keys})
        refs = {k[2] for k in keys}
        # Include all other months and undated rows in the ambiguity check.
        repeated = (steps.filter(kind__in=("payment", "ship"), details__ref__in=refs)
                    .order_by().values_list("order_id", "kind", "details__ref")
                    .annotate(total=Count("pk"), declarations=Count("pk", filter=Q(details__stage="已报关")))
                    .filter(total__gt=1))
        conflicts = set()
        for order, kind, ref, _, declarations in self.bounded(repeated):
            conflicts.add((order, kind, ref))
            if kind == "ship" and declarations > 1:
                conflicts.add((order, "declaration", ref))
        categories = {"收付款": "payment", "提单": "ship", DECLARATION: "declaration"}
        filings = (steps.filter(kind="attachment", actor=self.owner, details__category__in=list(categories),
                                details__reference__in=refs)
                   .order_by("pk").values_list("order_id", "pk", "details", Length("original__content")))
        latest = {}
        for order, pk, data, size in self.bounded(filings):
            key = (order, categories[data["category"]], data["reference"])
            if key in keys:
                latest[key] = pk, data, size
        return conflicts, latest

    def _freight_issues(self, latest):
        # Filing versions use exact text. Receipt review also compares stripped,
        # case-folded numbers. A second spelling can veto a match, never create one.
        keys = {key for _, key, _, step in self.entries if step in self.freight and key in latest}
        if not keys:
            return {}
        spellings = defaultdict(set)
        for order, _, ref in keys:
            spellings[order, ref.strip().casefold()].add(ref)
        # Include other months, but only within the owner's affected orders.
        rows = (TradeStep.objects.filter(order__owner=self.owner, order_id__in={key[0] for key in keys})
                .filter(Q(kind="payment") | Q(kind="attachment", actor=self.owner, details__category="收付款"))
                .order_by().values_list("order_id", "kind", "details"))
        try:
            for order, kind, data in self.bounded(rows):
                if not isinstance(data, dict):
                    continue
                ref = data.get("ref" if kind == "payment" else "reference")
                if isinstance(ref, str):
                    bucket = spellings.get((order, ref.strip().casefold()))
                    if bucket is not None:
                        bucket.add(ref)
        except PackLimit:
            return {key: "货代编号核对超出范围，请按订单核对原件" for key in keys}
        return {key: "货代流水或收付款原件的编号写法不一致，请核对原件归属" for key in keys
                if len(spellings[key[0], key[2].strip().casefold()]) > 1}

    def write(self, output, workbook, *, handoff=None):
        conflicts, latest = self.lookup()
        freight_issues = self._freight_issues(latest)
        notes = [f"{self.month} 月度凭证清单（内部核对）",
                 "行号对应随附核对表排序前的位置。按记账日、已报关日期或交提单副本日期归月，不按上传时间推断。",
                 "仅附本单同类编号唯一匹配的最新版。未关联、跨月归属不明或只写了存放位置的文件不附。",
                 "请另核报关单和税务资料。分享前请检查原件、备注以及人员和工资信息。", ""]
        if not self.entries:
            notes.append("本月没有可核对的收支或出运记录。")
        count = 0
        freight = defaultdict(list)
        with ZipFile(output, "w") as archive:
            archive.writestr(f"tradeloom-{self.month}.xlsx", workbook)
            for source, key, reason, step_id in self.entries:
                if not reason and key in conflicts:
                    reason = "本单同号记录不唯一，无法确定归属"
                if not reason and key in freight_issues:
                    reason = freight_issues[key]
                if not reason and key not in latest:
                    reason = "未找到同号原件，请核对归档类别和编号"
                if not reason:
                    pk, data, size = latest[key]
                    edition = data.get("edition")
                    suffix = str(data.get("filename", "")).rpartition(".")[2].lower()
                    if not size:
                        reason = "最新版原件缺失，未用旧版替代"
                    elif key[1] == "declaration" and (type(data.get("declaration_step")) is not int
                                                      or data["declaration_step"] != step_id):
                        reason = "最新版报关单未核对至本条出运记录，请核实原件"
                    elif (size > 8 * 1024**2 or suffix not in ("pdf", "png", "jpg", "jpeg")
                          or type(edition) is not int or edition < 1):
                        reason = "原件格式、大小或版本待核对"
                if reason:
                    notes.append(f"{source}　未附　{reason}")
                    if handoff is not None:
                        handoff.omitted(step_id, reason)
                    continue
                count += 1
                if count > MAX_FILES or output.tell() + size > MAX_BYTES:
                    raise PackLimit
                # The database payload is immutable. Neither the filename nor any note is a path.
                raw = OrderAttachment.objects.values_list("content", flat=True).get(
                    step_id=pk, step__order_id=key[0], step__order__owner=self.owner, step__kind="attachment")
                name = f"originals/{count:04}.{suffix}"
                archive.writestr(name, bytes(raw))
                if handoff is not None:
                    handoff.included(step_id, name, edition, raw)
                notes.append(f"{source}　已附　{data['category']} 第 {edition} 版　{name}")
                if step_id in self.freight:
                    currency, amount = self.freight[step_id]
                    freight[sha256(raw).digest(), currency].append((source, key[0], amount))

            # Only originals already included in this owner/month pack participate.
            # Equal file contents cannot establish a face value or a duplicate expense.
            for (_, currency), group in freight.items():
                if len(group) < 2:
                    continue
                orders = len({order for _, order, _ in group})
                total = sum(amount for _, _, amount in group)
                notes.append(f"货代凭证文件内容相同。{orders} 单，{len(group)} 笔，本月登记合计 {show(total)} {currency}。"
                             "请核对各单份额与整票金额，文件相同不能证明重复支出。")
                notes.append("、".join(f"{src}（{show(value)} {currency}）" for src, _, value in group))
                same_order = defaultdict(list)
                for src, order, value in group:
                    same_order[order, value].append(src)
                for sources in same_order.values():
                    if len(sources) > 1:
                        notes.append("同单同额、编号不同，请核对是否重复登记。" + "、".join(sources))
            notes.append(f"共附 {count} 份，未附 {len(self.entries) - count} 条。")
            if handoff is not None:
                handoff.finish(archive, notes, workbook)
            archive.writestr("index.txt", "\n".join(notes).encode("utf-8-sig"))
        if output.tell() > MAX_BYTES:
            raise PackLimit


def month_export(request):
    data = request.POST
    if (data.getlist("action") not in (["month_book"], ["month_evidence"])
            or len(data.getlist("month")) != 1
            or data.getlist("include_rates") not in ([], ["on"])):
        return HttpResponseBadRequest("请重新选择一个记账月份和导出选项。")
    month = data["month"]
    include_rates = "include_rates" in data
    if data["action"] == "month_book":
        return month_book(request.user, month, include_rates=include_rates)
    pack = MonthEvidence(request.user, month)
    output = SpooledTemporaryFile(max_size=2 * 1024**2)
    try:
        book = month_book(request.user, month, include_rates=include_rates, evidence=pack)
        if book.status_code != 200:
            output.close()
            return book
        pack.write(output, book.content)
        output.seek(0)
        response = FileResponse(output, as_attachment=True, filename=f"tradeloom-accounting-{month}.zip",
                                content_type="application/zip")
        response["Cache-Control"] = "private, no-store"
        response["X-Content-Type-Options"] = "nosniff"
        return response
    except PackLimit:
        output.close()
        return HttpResponseBadRequest("凭证包超出限制（每类查询最多 5000 条、原件 128 份、整包 48 MB）。"
                                      "请单独下载核对表，再按订单下载原件。")
    except Exception:
        output.close()
        raise
