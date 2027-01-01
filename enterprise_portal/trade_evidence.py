"""Owner-initiated local archive. Stored text is never treated as a file path."""
import json
from collections import Counter
from datetime import date
from io import BytesIO
from pathlib import PurePath
from zipfile import ZIP_DEFLATED, ZipFile

from django import forms
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import FileResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone

from .deadlines import OriginalFileField
from .models import OrderAttachment, PurchaseReturn, TradeOrder, TradeStep
from .trade_forms import ExplicitCheck, SECTIONS
from .trade_payment_check import valid_payment


TITLES = {"paper": "外部单据明细", "paper_check": "单据核对", "carton_limit": "箱重限制",
          "supplier_progress": "供应商履约进度", "export_event": "出口履约记录",
          "idle":"停工登记", "idle_cancel":"停工撤回",
          "attachment":"凭据归档", "work_rate":"工价核算", "floor_move":"工序交出", "floor_receipt":"工序接收核对",
          "floor_layout":"定置与动线", "floor_verify":"定置核实",
          "floor_check":"现场巡检", "floor_review":"整改和复查", "route_template":"另存工艺路线"}
EXTRA = {"result": "处理结果", "process_basis": "签约工艺依据", "proof_results": "产前样核对结果",
         "mark_rows": "箱唛", "inspection": "到货检查", "snapshot": "核对时的明细", "row": "原单明细",
         "batch": "来源编号", "status": "进展", "source": "来源", "label": "原记录", "outstanding": "差额",
         "link_ids": "已核实用料记录", "pack": "装箱记录", "end": "末箱号",
         "category": "类别", "reference": "关联凭据", "filename": "文件名", "edition": "文件版本",
         "declaration_step": "已报关进度记录号"}
TOPICS = (("客户与报价", "lead offer labor cost draft"),
          ("合同与样品", "contract proof sample parcel design trial precheck"),
          ("采购与收料", "material supplier_progress stock remnant reuse payable settle"),
          ("生产与抽检", "review plan report work_rate quality floor_layout floor_verify floor_move floor_receipt floor_check floor_review "
                       "idle idle_cancel route_template assign"),
          ("装箱与出运", "pack ship transport transit release booking_info customs_info invoice_info freight carton_limit export_event"),
          ("收付款", "payment bank_review cash_review finance_review bl_collection"), ("争议与追偿", "lot_link complaint claim"),
          ("外部单据", "paper paper_check attachment"))
TOPIC_BY_KIND = {kind: title for title, kinds in TOPICS for kind in kinds.split()}
RELATED = {
    "export_event": {"label":"履约事项", "day":"实际发生日期", "reference":"关联凭据", "note":"登记依据",
                     "source_step":"关联记录号", "replaces":"更正记录号"},
    "supplier_progress": {"vendor": "供应商", "purchase": "采购单号", "lines": "物料记录号",
                          "sample_due": "打样截止日", "sample_done": "打样完成日",
                          "production_due": "生产截止日", "production_done": "生产完成日",
                          "dispatch_due": "发货截止日", "dispatch_done": "发货完成日",
                          "progress_note": "核对依据或本次跟进结果"},
    "bl_collection": {"copy_ref":"提单副本编号", "copy_day":"交副本日期", "outstanding":"催收时待收金额", "currency":"币种"},
    "finance_review": {"payment_id":"流水记录号", "decision":"核销结论", "reason":"核销依据"},
    "cash_review": {"payments": "已核流水记录号", "balance": "复核时合同额减实收"},
    "release": {"paid_at_release": "放单时实收", "copy_ref": "提单副本凭据", "copy_day": "交副本日期"},
    "precheck": {"designs": "核对时款式记录号", "missing": "还缺依据"},
    "idle": {"start": "停工开始", "end": "实际复工", "minutes": "停工分钟", "plan": "工序记录号",
             "people": "受影响人数", "reason": "原因", "note": "现场情况与处理结果"},
    "idle_cancel": {"original": "撤回的停工记录号", "explanation": "撤回原因"},
}
MAX_BYTES = 48 * 1024**2
DECLARATION = "报关单"
TYPES = ("销售合同", "客户确认与来信", "产前样", "来料检验", "出货抽检", "装柜与封箱", "提单", DECLARATION, "收付款", "客诉与追偿")


class FileForm(forms.Form):
    category = forms.ChoiceField(label="归档类别", choices=[(k,k) for k in TYPES + ("订舱单", "进仓凭据", "磅单", "装船凭据")])
    reference = forms.CharField(label="单号、款号、批号或箱号及说明", max_length=150)
    attachment = OriginalFileField(label="原件（PDF、JPG 或 PNG，最大 8 MB）",
                                   widget=forms.FileInput(attrs={"accept":".pdf,.jpg,.jpeg,.png"}))
    confirm_file = forms.BooleanField(widget=ExplicitCheck, label="已核对属于本单，同类别同说明按新版本归档并保留原件")


@transaction.atomic
def file_original(user, order_id, revision, data):
    order = get_object_or_404(TradeOrder.objects.select_for_update(), pk=order_id, owner=user)
    if str(order.revision) != revision:
        raise ValidationError("订单有新记录，请刷新后再归档。")
    name, raw = data["attachment"]
    group = dict(category=data["category"], reference=data["reference"])
    if group["category"] == DECLARATION:
        events = list(order.steps.filter(kind="ship", details__stage="已报关", details__ref=group["reference"])
                      .values_list("pk", "details__day")[:2])
        if len(events) != 1:
            raise ValidationError("请核对本单唯一的同号“已报关”记录，说明栏只填报关号。")
        step_id, day = events[0]
        try:
            if date.fromisoformat(day).isoformat() != day:
                raise ValueError
        except (TypeError, ValueError):
            raise ValidationError("本单报关日期无效，请核对出运记录。") from None
        group["declaration_step"] = step_id
    last = order.steps.filter(kind="attachment", details__category=group["category"],
                              details__reference=group["reference"]).last()
    previous = getattr(last, "original", None)
    if previous and bytes(previous.content) == raw:
        raise ValidationError("文件内容与上次相同，无需重复归档。")
    edition = last.details["edition"] + 1 if last else 1
    step = TradeStep.objects.create(order=order, actor=user, kind="attachment",
                                    details=dict(group, filename=name, edition=edition))
    OrderAttachment.objects.create(step=step, content=raw)
    order.revision += 1
    order.save(update_fields=["revision","updated"])


def original_download(user, order, value):
    if not value.isascii() or not value.isdecimal() or len(value)>18:
        from django.http import Http404
        raise Http404
    row = get_object_or_404(OrderAttachment.objects.exclude(content=b"").select_related("step"), step_id=value,
                            step__order=order, step__order__owner=user, step__kind="attachment")
    response = FileResponse(BytesIO(row.content), as_attachment=True, content_type="application/octet-stream",
                            filename=row.step.details["filename"])
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def describe(step):
    title, fields = SECTIONS.get(step.kind, (TITLES.get(step.kind, step.kind), {}))
    time = timezone.localtime(step.created).isoformat(timespec="seconds")
    lines = [f"#{step.pk}　{time}　{title}　经办账号编号 {step.actor_id}"]
    if not isinstance(step.details, dict):
        issue = "流水结构待核对" if step.kind == "payment" else "记录结构待核对"
        return lines[0] + "\n" + issue + "，原始内容见 03。"
    for key, value in step.details.items():
        field = fields.get(key)
        label = field.label if field is not None else RELATED.get(step.kind, {}).get(key, EXTRA.get(key))
        if step.kind in ("floor_check", "floor_review"):
            from .trade_site_checks import Check, Review
            check_field = (Check if step.kind == "floor_check" else Review).base_fields.get(key)
            label = check_field.label if check_field else "日期" if key == "day" else None
        if step.kind in ("floor_move", "floor_receipt", "floor_layout", "floor_verify"):
            from .trade_floor import Layout, Move, Receive, Verify
            model = {"floor_move": Move, "floor_receipt": Receive, "floor_layout": Layout, "floor_verify": Verify}
            item_field = model[step.kind].base_fields.get(key)
            label = item_field.label if item_field else {"route": "交接路线", "layout": "定置编号", "zone": "分区"}.get(key)
        if step.kind == "work_rate":
            label = {"report_id":"日报编号", "payee":"个人或班组", "shift":"班次", "method":"计价方式",
                     "wage_rate":"单价", "quantity":"计价数量", "amount":"工钱（元）", "evidence":"依据"}.get(key)
        if not label or value in (None, "", [], {}) or key == "prior":
            continue
        if isinstance(value, list) and (key in ("payments", "designs", "missing")
                                       or (step.kind == "supplier_progress" and key == "lines")):
            value = "、".join(map(str, value))
        elif isinstance(value, (list, dict)):
            value = json.dumps(value, ensure_ascii=False)
        elif field is not None and hasattr(field, "choices"):
            value = dict(field.choices).get(value, value)
        if isinstance(value, bool):
            value = "是" if value else "否"
        lines.append(f"{label}　{value}")
    return "\n".join(lines)


class BillReleaseReview:
    """Read the order's append-only steps in ID order. Never infer which file was released."""

    def __init__(self, owner_id):
        self.owner_id = owner_id
        self.ship_refs = Counter()
        self.release = None

    def record(self, step):
        data = step.details if isinstance(step.details, dict) else {}
        if step.kind == "release":
            self.release = step
            ref = data.get("copy_ref")
            self.ref = ref if isinstance(ref, str) and ref.strip() else None
            self.later_copy = self.later_filing = False
        elif step.kind == "ship":
            if isinstance(data.get("ref"), str):
                self.ship_refs[data["ref"]] += 1
            if self.release and data.get("stage") == "已交提单副本":
                self.later_copy = True
        elif (step.kind == "attachment" and self.release and self.ref and step.actor_id == self.owner_id
              and data.get("category") == "提单" and data.get("reference") == self.ref):
            self.later_filing = True

    def notes(self):
        if not self.release:
            return []
        lines = ["放单记录未指定提单原件版本，请对照历史登记与当前归档。"]
        if self.later_filing:
            lines.append("放单登记后有同号提单归档，请核对新增记录和原件。")
        if self.later_copy:
            lines.append("放单登记后有新的交单记录，请分别核对两次登记的提单号和日期。")
        if self.ref and self.ship_refs[self.ref] > 1:
            lines.append("同号出运记录不唯一，请核对提单归属。")
        return lines


def _proof_gaps(records, latest, indexed, freight):
    # A shipment number also used at another stage cannot identify the bill on its own.
    counts = Counter(key for _, key, _ in records)
    # Match the monthly freight check. A spelling variant can flag a conflict,
    # never link a payment to a file or turn another edition into a new reference.
    spellings = Counter(ref.strip().casefold() for category, ref in counts.keys() | latest.keys()
                        if category == "收付款") if freight else {}
    for number, key, required in records:
        if not required:
            continue
        category, ref = key
        if not ref.strip():
            reason = "未填编号，无法比对原件"
        elif key not in latest:
            reason = "未找到同类同号的归档原件"
        elif latest[key] not in indexed:
            reason = "最新归档记录缺少原件，请核对历史版本"
        elif counts[key] > 1:
            reason = "同号记录不唯一，请核对原件归属"
        elif number in freight and spellings[ref.strip().casefold()] > 1:
            reason = "货代流水或收付款原件的编号写法不一致，请核对原件归属"
        else:
            continue
        yield f"待核对　{category}记录 #{number}　{reason}"


@transaction.atomic
def evidence_bundle(user, order_id, revision, *, originals, copies=False):
    order = get_object_or_404(TradeOrder.objects.select_for_update(), pk=order_id, owner=user)
    if str(order.revision) != revision:
        raise ValidationError("单据有新记录，请刷新后重新导出。")
    notes = [f"订单 {order.number}　第 {order.revision} 版　{order.customer}　{order.currency}",
             "导出时间　" + timezone.localtime().isoformat(timespec="seconds"),
             "仅供内部核对，含采购、报价和收付款信息。请先审查再分享。",
             "履历按记录顺序列出，包括旧版和已撤回内容。说明、照片位置和凭据编号不能代替原件。",
             "原件仅含本单已归档的文件，含历史版。" if originals else "本次不附签章或其他原件。",
             "已选随包附上签章所关联的核对稿。核对稿不代替签章原件。" if copies else "未附采购核对稿文件。",
             "归档类别由经办人选择，请对照原件核验真伪和完整性。", ""]
    result = BytesIO()
    used = 0
    with ZipFile(result, "w", compression=ZIP_DEFLATED, compresslevel=3) as archive:
        def add(filename, payload):
            nonlocal used
            used += len(payload)
            if used > MAX_BYTES:
                raise ValidationError("资料超过 48 MB，请取消附带文件，并在采购回签逐份下载签章及核对稿。")
            archive.writestr(filename, payload)

        contracts = PurchaseReturn.objects.filter(order=order).select_for_update(of=("self",)).select_related(
            "receipt__draft").order_by("sent", "pk")
        if not copies:
            contracts = contracts.defer("receipt__draft__content")
        if not originals:
            contracts = contracts.defer("receipt__content")
        originals_count = copies_count = 0
        from .deadlines import signing_summary, today
        as_of = today()
        for i, contract in enumerate(contracts.iterator(chunk_size=1 if originals or copies else 50), 1):
            receipt = getattr(contract, "receipt", None)
            notes.append(f"采购 {i}　{contract.vendor}　{contract.purchase}　第 {contract.revision} 版")
            notes.append(f"发出 {contract.sent}　确认 {contract.confirmed or '未确认'}　应回签 {contract.due or '待定'}")
            audit = signing_summary(contract, as_of)
            notes.append(f"约定口径　{audit['start']} · {contract.workdays} 个工作日 · 指定截止日 {contract.override or '无'}"
                         f" · {audit['agreed_status']}")
            notes.append(f"发出后 1 个工作日参考　{audit['reference'] or '待核对'} · {audit['dispatch_status']}")
            notes.append(f"保密生效日　{contract.secret_from or '未登记'} · 截至 {as_of} {audit['effect']} · {audit['scope']}")
            notes.append("仅供内部核对，签章不授予向第三方提供或展示合同与款式的权限。")
            notes.append("约定　" + (contract.terms or "未登记"))
            if not receipt:
                notes.append("未归档签章文件")
                continue
            notes.append(f"收到 {receipt.received.isoformat()}　原名 {receipt.filename}")
            draft = receipt.draft
            if not draft:
                notes.append("签章未关联核对稿，不能按最新稿推定。")
            elif (draft.order_id, draft.vendor, draft.purchase) != (order.pk, contract.vendor, contract.purchase):
                notes.append("签章关联信息不符，已排除该核对稿，请复查。")
            else:
                notes.append(f"签章对应核对稿　{draft.edition}　制单日 {draft.dated}　来自订单第 {draft.revision} 版")
                if copies:
                    path = f"回签对应核对稿/采购-{i:04}.xlsx"
                    add(path, bytes(draft.content))
                    copies_count += 1
                    notes.append("核对稿位置　" + path)
            if originals:
                suffix = PurePath(receipt.filename).suffix.lower()
                safe = suffix if suffix in {".pdf",".png",".jpg",".jpeg"} else ".bin"
                name = f"采购签章/采购-{i:04}{safe}"
                add(name, bytes(receipt.content))
                originals_count += 1
                notes.append("包内位置　" + name)
        notes.append(f"\n采购签章随包 {originals_count} 份")
        notes.append(f"签章对应核对稿随包 {copies_count} 份")
        found, indexed = set(), set()
        files = (OrderAttachment.objects.filter(step__order=order, step__kind="attachment")
                 # An empty stored file is missing evidence, even in an index-only export.
                 .exclude(content=b"").select_related("step").order_by("step_id"))
        if not originals:
            files = files.defer("content")
        for row in files.iterator(chunk_size=1 if originals else 50):
            d = row.step.details
            indexed.add(row.step_id)
            found.add(d["category"])
            notes.append(f'#{row.step_id}　{d["category"]}　{d["reference"]}　第 {d["edition"]} 版　{d["filename"]}')
            if originals:
                suffix = PurePath(d["filename"]).suffix.lower()
                safe = suffix if suffix in {".pdf",".png",".jpg",".jpeg"} else ".bin"
                name = f"其他原件/记录-{row.step_id}{safe}"
                add(name, bytes(row.content))
                notes.append("包内位置　" + name)
        if missing := [k for k in TYPES if k not in found]:
            notes.append("未归档类别（按需核实）　" + "、".join(missing))
        counts = {topic:0 for topic, _ in TOPICS}
        timeline, raw = BytesIO(), BytesIO()
        records, latest, freight = [], {}, set()
        bill_review = BillReleaseReview(order.owner_id)
        for step in order.steps.iterator(chunk_size=100):
            bill_review.record(step)
            if step.kind in ("payment", "ship"):
                category = "收付款" if step.kind == "payment" else "提单"
                ref = step.details.get("ref") if isinstance(step.details, dict) else None
                key = (category, ref if isinstance(ref, str) else "")
                required = step.kind == "payment" or step.details.get("stage") == "已交提单副本"
                records.append((step.pk, key, required))
                if (step.kind == "payment" and valid_payment(step.details)
                        and step.details["direction"] == "实际支出" and step.details.get("expense_type") == "货代"
                        and order.currency and order.currency.isascii() and order.currency.isalpha()):
                    freight.add(step.pk)
            elif step.kind == "attachment" and step.actor_id == order.owner_id:
                category, ref = step.details.get("category"), step.details.get("reference")
                if category in ("收付款", "提单") and isinstance(ref, str):
                    latest[category, ref] = step.pk
            # Category coverage alone can hide one missing edition among several.
            if step.kind == "attachment" and step.pk not in indexed:
                d = step.details
                notes.append(f'#{step.pk}　{d.get("category", "")}　{d.get("reference", "")}　'
                             f'第 {d.get("edition", "待核对")} 版　原件缺失，请核查归档记录。')
            topic = TOPIC_BY_KIND.get(step.kind, "其他记录")
            counts[topic] = counts.get(topic, 0) + 1
            description = describe(step)
            if step.kind == "cost" and step.actor_id == order.owner_id and isinstance(step.details, dict):
                from .trade_views import _saved_sheet_source
                source = _saved_sheet_source(step)
                if source and source["cache_warning"]:
                    description += "\n" + source["cache_warning"]
            timeline.write((description+"\n\n").encode("utf-8"))
            raw.write((json.dumps(dict(number=step.pk, kind=step.kind, actor=step.actor_id,
                                       created=step.created.isoformat(), details=step.details),
                                  ensure_ascii=False)+"\n").encode("utf-8"))
            if timeline.tell()+raw.tell()+used > MAX_BYTES:
                raise ValidationError("本单文字和原件超过 48 MB，请分别下载记录和签章文件。")
        notes.extend(bill_review.notes())
        if gaps := list(_proof_gaps(records, latest, indexed, freight)):
            notes.append("\n收付款与交提单副本待核对项（记录号见 02）")
            notes.append("只查本人在本单归档的同类原件。归档说明须与流水号或提单号完全相同，同号仍须核实原件。")
            notes.extend(gaps)
        notes.append(f"\n操作履历共 {sum(counts.values())} 条。以下为操作次数，包含历次修订和撤回。")
        for topic, count in counts.items():
            notes.append(f"{topic}　{count} 条记录" if count else topic+"　未见对应记录")
        add("01-先看这里.txt", "\n".join(notes).encode("utf-8-sig"))
        add("02-操作与凭据.txt", timeline.getvalue() or "暂无记录".encode())
        add("03-原始记录.jsonl", raw.getvalue())
    result.seek(0)
    response = FileResponse(result, as_attachment=True, content_type="application/zip",
                            filename=f"order-{order.pk}-r{order.revision}.zip")
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response
