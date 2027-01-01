"""Owner ERP provenance. Read local metadata only, never start a sync or a health check."""
from datetime import date
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.db.models import Exists, F, OuterRef, Q, Subquery
from django.db.models.fields.json import KT
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone

from workbench.models import ErpNextDraftOperation, OwnerQuoteErpDraftLink, WorkbookSnapshot

from .models import TradeStep, WorkbookImport
from .policy import can_view_business_workflows
from .trade_payment_check import valid_payment


# Translate known recorded failures only. Never display adapter text or infer
# the current state of an external system from a historical receipt.
_READBACK_ERRORS = {
    "unavailable": "当时未取得可用结果。",
    "invalid_response": "当时返回的草稿未通过核对。",
    "not_found": "当时未找到对应草稿。",
    "rate_limited": "当时请求受到频率限制。",
    "unauthorized": "当时未通过授权核对。",
    "forbidden": "当时未获访问许可。",
    "not_configured": "当时尚未配置。",
    "invalid_configuration": "当时配置未通过核对。",
    "http_error": "当时请求失败。",
    "conflict": "当时存在版本冲突。",
}


def _stamp(instant):
    return timezone.localtime(instant).strftime("%Y-%m-%d %H:%M:%S")


def _card(title, scope, href, value, as_of, detail, state):
    return dict(title=title, scope=scope, href=href, value=value, as_of=as_of, detail=detail, state=state)


def _empty(title, scope, href):
    return _card(title, scope, href, "暂无记录", "暂无时间", "尚无本账号的本地记录，不能据此判断业务量。", "empty")


def _age(day, today):
    # No contractual expiry window. Show the age of the evidence itself.
    days = (today - day).days
    if days < 0:
        return "日期晚于今天，请核对。"
    if days:
        return f"距今 {days} 天，历史记录可能已过期。"
    return "今天有记录。"


def _workbook(user, today):
    title, scope = "工作簿导入", "本账号 · 最近一次新建导入回执"
    # Byte storage and parser snapshots are shared. Only the owner's receipt
    # determines the date and the destination. A retry cannot refresh it.
    preview = WorkbookSnapshot.objects.filter(
        source_id=OuterRef("source_id"), status="ready", sheets__sheet_index=1)
    receipt = (WorkbookImport.objects.filter(owner=user).annotate(preview=Exists(preview))
               .order_by("-created_at", "pk").values("pk", "created_at", "preview").first())
    listing = reverse("enterprise-workbooks")
    if not receipt:
        return _empty(title, scope, listing)
    stamp = receipt["created_at"]
    href = reverse("enterprise-workbook-detail", args=[receipt["pk"]]) if receipt["preview"] else listing
    detail = _age(timezone.localdate(stamp), today) + "同一文件重复导入沿用原回执。未记录外部抓取时间。"
    if not receipt["preview"]:
        detail += "缺少可预览的工作表，请回导入列表核对。"
    return _card(title, scope, href, "已有导入回执" if receipt["preview"] else "预览待核对",
                 "本地接收 " + _stamp(stamp), detail,
                 "ready" if receipt["preview"] and timezone.localdate(stamp) <= today else "incomplete")


def _posting(user, kind, today):
    payment = kind == "payment"
    title = "收支流水" if payment else "出运进度"
    scope = "本账号订单 · 最近保存的一笔" if payment else "本账号订单 · 最近保存的一条"
    url = reverse("enterprise-trade-shipping")
    fields = ["day", "ref", "direction", "amount"] if payment else ["day", "ref", "stage"]
    row = (TradeStep.objects.filter(order__owner=user, kind=kind).order_by("-pk")
           .values("order_id", "created", *("details__" + key for key in fields)).first())
    if not row:
        return _empty(title, scope, url)
    href = url + "?" + urlencode({"order": row["order_id"], "tab": kind})
    data = {key: row["details__" + key] for key in fields}
    day = data["day"]
    issues = []
    try:
        posted = date.fromisoformat(day)
        if posted.isoformat() != day:
            raise ValueError
    except (TypeError, ValueError):
        posted = None
    if not posted or posted > today:
        issues.append("业务日期缺失、无效或晚于今天")
    if not isinstance(data["ref"], str) or not data["ref"].strip():
        issues.append("缺少单号")
    if payment and posted and not valid_payment(data):
        issues.append("记账日、方向或金额待核对")
    if not payment and data["stage"] not in ("已订舱", "已报关", "已出运", "已交提单副本"):
        issues.append("出运阶段待核对")
    value = (("记账日 " if payment else "进度日 ") + day) if posted else "日期待核对"
    detail = "、".join(issues) + "。" if issues else ""
    if posted and posted <= today:
        detail += _age(posted, today)
    detail += "登记流水不能证明银行已核对。" if payment else "登记进度不能证明客户签收。"
    return _card(title, scope, href, value, "本地保存 " + _stamp(row["created"]), detail,
                 "incomplete" if issues else "ready")


def _quotation(user, today):
    title, scope = "ERPNext 报价草稿", "本账号 · 最近更新的报价档位操作"
    url = reverse("enterprise-owner-quote-drafts")
    op = ErpNextDraftOperation
    # The quotation bridge uses an owner-specific link to a legacy owner-null
    # operation. Require the exact key and both revision ownership boundaries.
    links = (OwnerQuoteErpDraftLink.objects.filter(owner=user, revision__owner=user, revision__draft__owner=user)
             .filter(Q(operation__isnull=True) | (
                 Q(operation__doctype="Quotation", operation__source=op.Source.LOCAL_WORKBENCH,
                   operation__workflow__isnull=True, operation__action=op.Action.CREATE,
                   operation__idempotency_key=F("idempotency_key"))
                 & (Q(operation__owner__isnull=True) | Q(operation__owner=user)))))
    confirmed = (links.filter(operation__status=op.Status.SUCCEEDED, operation__error_code="",
                              operation__receipt__doctype="Quotation",
                              operation__receipt__data__docstatus=0)
                 .exclude(operation__remote_name="").exclude(operation__instance_id="")
                 .exclude(operation__remote_modified="")
                 .alias(body=F("operation__receipt"))
                 .alias(receipt_name=KT("body__data__name"),
                        receipt_instance=KT("body__external_ref__instance_id"),
                        receipt_version=KT("body__data__modified"),
                        ref_version=KT("body__external_ref__modified"))
                 .filter(receipt_name=F("operation__remote_name"), receipt_instance=F("operation__instance_id"),
                         receipt_version=F("operation__remote_modified"), ref_version=F("operation__remote_modified")))
    same_instance = (confirmed.filter(operation__instance_id=OuterRef("operation__instance_id"))
                     .order_by("-operation__updated_at").values("operation__updated_at")[:1])
    latest = (links.annotate(saved=Coalesce("operation__updated_at", "created_at"),
                             confirmed=Exists(confirmed.filter(pk=OuterRef("pk"))),
                             previous=Subquery(same_instance))
              .order_by("-saved", "-created_at", "-pk")
              .values("revision__draft_id", "revision__revision", "revision__draft__latest_revision",
                      "operation__status", "operation__error_code", "saved", "confirmed", "previous").first())
    if not latest:
        return _empty(title, scope, url)
    version = latest["revision__revision"]
    href = url + "?" + urlencode({"draft": latest["revision__draft_id"], "revision": version})
    status = latest["operation__status"]
    detail = f"报价第 {version} 版。本地记录更新于 {_stamp(latest['saved'])}。"
    if latest["confirmed"]:
        stale = version != latest["revision__draft__latest_revision"]
        state, value = ("incomplete", "旧版已回读") if stale else ("ready", "草稿已回读")
        if stale:
            detail += "已有新版报价，旧回执不适用于新版。"
    else:
        state = "unavailable" if status == op.Status.OUTCOME_UNKNOWN else "incomplete"
        value = {op.Status.CONFLICT: "版本冲突", op.Status.RESERVED: "等待回读",
                 op.Status.OUTCOME_UNKNOWN: "结果待核对", op.Status.SUCCEEDED: "回执不完整",
                 None: "操作尚未确认"}.get(status, "状态待核对")
        detail += _READBACK_ERRORS.get(latest["operation__error_code"], "未取得本次有效回执。")
        if latest["previous"]:
            detail += "上次成功仅供参考，可能属于其他报价，不能代替本次结果。"
    last = latest["previous"]
    as_of = "同一实例最近成功回读 " + _stamp(last) if last else "无可核对的成功时间"
    if last:
        detail += _age(timezone.localdate(last), today)
        if timezone.localdate(last) > today:
            state = "incomplete"
    return _card(title, scope, href, value, as_of, detail + "仅看本地记录，未检查当前连接。", state)


def owner_sources(user):
    """Small local source readout for the verified owner view. No business totals."""
    if not getattr(user, "is_authenticated", False) or not user.is_active or not user.pk:
        return []
    # A long-lived caller may retain cached grants after permission withdrawal.
    current = get_user_model().objects.filter(pk=user.pk, is_active=True).only("is_superuser", "is_active").first()
    if current is None or not can_view_business_workflows(current):
        return []
    today = timezone.localdate()
    return [_workbook(current, today), _posting(current, "payment", today),
            _posting(current, "ship", today), _quotation(current, today)]
