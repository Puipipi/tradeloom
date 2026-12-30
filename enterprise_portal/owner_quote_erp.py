"""Narrow owner-quote to ERPNext Quotation draft bridge."""
from __future__ import annotations

import hashlib
import json

from django.db import IntegrityError, transaction
from django.utils import timezone

from workbench.erpnext import api as erpnext_api
from workbench.erpnext.client import ErpNextError
from workbench.erpnext.drafts import DraftOperationError, create_quotation_draft
from workbench.models import OwnerQuoteErpDraftLink

from .models import BusinessQuoteDraft, BusinessQuoteRevision
from .owner_quotes import quote_date_status, quote_snapshot_digest
from .policy import capability_policy, is_enterprise_owner


class OwnerQuoteErpError(ValueError):
    def __init__(self, message: str, *, status: int = 409):
        self.status = status
        super().__init__(message)


def _active_record(client, doctype: str, code: str):
    try:
        record = client.get_record(doctype, code)
    except (ErpNextError, ValueError):
        raise OwnerQuoteErpError(f"无法通过只读 ERP 适配器核实所选 {doctype} 编号。", status=422) from None
    if record.doctype != doctype or record.data.get("name") != code:
        raise OwnerQuoteErpError(f"ERP {doctype} 编号回读不匹配。", status=422)
    return record.data


def _tier(snapshot: dict, quantity: str):
    tiers = snapshot.get("calculation", {}).get("tiers")
    if not isinstance(tiers, list):
        raise OwnerQuoteErpError("已保存报价档位格式无效。")
    for index, row in enumerate(tiers):
        if isinstance(row, dict) and row.get("quantity") == quantity:
            return index, row
    raise OwnerQuoteErpError("所选数量档不属于此已保存报价版本。", status=422)


def _check_validity(snapshot):
    if quote_date_status(snapshot, timezone.localdate()) != "current":
        raise OwnerQuoteErpError("此报价已过期、日期无效或尚未生效。", status=409)


def _payload(revision: BusinessQuoteRevision, tier: dict, mapping: dict[str, str]) -> dict:
    snapshot = revision.snapshot
    if quote_snapshot_digest(snapshot) != revision.payload_digest:
        raise OwnerQuoteErpError("报价内容与保存凭据不一致，请核对原始依据后保存新版本。")
    quote_unit = snapshot.get("quote_unit")
    currency = snapshot.get("quote_currency")
    valid_until = snapshot.get("valid_until")
    quote_date = snapshot.get("quote_date")
    if not all(isinstance(value, str) and value for value in (quote_unit, currency, valid_until, quote_date)):
        raise OwnerQuoteErpError("已保存报价缺少日期、币种或单位。")
    _check_validity(snapshot)

    client = erpnext_api._client_from_settings()
    if client is None:
        raise OwnerQuoteErpError("ERPNext 尚未配置。", status=503)
    company = _active_record(client, "Company", mapping["company_code"])
    customer = _active_record(client, "Customer", mapping["customer_code"])
    item = _active_record(client, "Item", mapping["item_code"])
    for doctype, record in (("Customer", customer), ("Item", item)):
        if record.get("disabled") not in (False, 0):
            raise OwnerQuoteErpError(f"所選 ERP {doctype} 已停用或状态未核实。", status=422)
    if item.get("stock_uom") != quote_unit:
        raise OwnerQuoteErpError("报价单位与所选 ERP 商品的库存单位不完全一致；此流程不做单位换算。", status=422)
    if company.get("default_currency") != currency:
        raise OwnerQuoteErpError("报价币种与所选 ERP 公司默认币种不一致；此流程不做汇率换算。", status=422)
    if company.get("is_group") not in (False, 0):
        raise OwnerQuoteErpError("所选 ERP 公司不是已核实的可交易公司记录。", status=422)

    # Mapping reads can outlive the request's cached permissions, revision and local day.
    current = BusinessQuoteDraft.objects.select_related("owner").filter(
        pk=revision.draft_id, owner_id=revision.owner_id,
    ).first()
    if not current or not is_enterprise_owner(current.owner) or not capability_policy(current.owner)["quotation_data"]:
        raise OwnerQuoteErpError("报价权限已变化，请返回工作总览重新核对。", status=403)
    if current.latest_revision != revision.revision:
        raise OwnerQuoteErpError("所选报价版本已过时，请先选择当前版本。", status=409)
    _check_validity(snapshot)

    return client, {
        "company": mapping["company_code"],
        "party_name": mapping["customer_code"],
        "transaction_date": quote_date,
        "valid_till": valid_until,
        "currency": currency,
        "items": [{
            "item_code": mapping["item_code"],
            "qty": tier["quantity"],
            "rate": tier["unit_price"],
            "uom": quote_unit,
        }],
    }


def _key(instance_id: str, owner_id: int, revision: BusinessQuoteRevision, tier_key: str) -> str:
    identity = json.dumps([instance_id, str(owner_id), str(revision.pk), tier_key], separators=(",", ":"))
    return "owner-quote-" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _result_for_link(link: OwnerQuoteErpDraftLink):
    if link.operation_id:
        from workbench.erpnext.drafts import get_quotation_draft_operation
        client = erpnext_api._client_from_settings()
        if client is not None and client.instance_id != link.operation.instance_id:
            raise OwnerQuoteErpError("ERPNext 实例已变化，请在原实例核对这次操作。")
        # The existing operation lookup already reconciles matching remote records.
        # A create key is scoped to one instance and must not be replayed elsewhere.
        return get_quotation_draft_operation(client, link.operation_id)
    revision = link.revision
    if revision.revision != revision.draft.latest_revision:
        raise OwnerQuoteErpError("此报价版本已过时，尚无 ERP 操作可恢复；请先选择当前版本。")
    _, tier = _tier(revision.snapshot, link.mapping["quantity"])
    client, payload = _payload(revision, tier, link.mapping)
    result = create_quotation_draft(client, idempotency_key=link.idempotency_key, payload=payload)
    link.operation = result.operation
    link.save(update_fields=["operation", "updated_at"])
    return result


def reconcile_owner_quote_link(owner, link_id):
    try:
        link = OwnerQuoteErpDraftLink.objects.select_related("revision__draft").get(pk=link_id, owner=owner)
    except OwnerQuoteErpDraftLink.DoesNotExist:
        raise OwnerQuoteErpError("找不到此用户的 ERP 草稿操作。", status=404) from None
    return _result_for_link(link)


def create_or_reconcile_owner_quote_draft(owner, revision_id, quantity, mapping, *, retry=False):
    """Create one confirmed local draft, or reconcile the same persisted operation."""
    try:
        revision = BusinessQuoteRevision.objects.select_related("draft").get(
            pk=revision_id, owner=owner, draft__owner=owner,
        )
    except BusinessQuoteRevision.DoesNotExist:
        raise OwnerQuoteErpError("找不到此用户的已保存报价版本。", status=404) from None
    if revision.revision != revision.draft.latest_revision and not retry:
        raise OwnerQuoteErpError("所选报价版本已过时，请先选择当前版本。", status=409)
    index, tier = _tier(revision.snapshot, quantity)
    canonical_mapping = {
        "company_code": mapping.get("company_code", "").strip(),
        "customer_code": mapping.get("customer_code", "").strip(),
        "item_code": mapping.get("item_code", "").strip(),
        "quantity": tier["quantity"],
    }
    for value in canonical_mapping.values():
        if not value or len(value) > 255 or any(ord(ch) < 32 for ch in value):
            raise OwnerQuoteErpError("请核对公司、客户、商品编号和数量档。", status=422)

    if retry:
        try:
            link = OwnerQuoteErpDraftLink.objects.get(owner=owner, revision=revision,
                                                       tier_key=hashlib.sha256(f"{index}:{tier['quantity']}".encode()).hexdigest())
        except OwnerQuoteErpDraftLink.DoesNotExist:
            raise OwnerQuoteErpError("找不到此报价档位的 ERP 操作记录。", status=404) from None
        return _result_for_link(link)

    client, payload = _payload(revision, tier, canonical_mapping)
    if client.instance_id is None:
        raise OwnerQuoteErpError("ERPNext 实例尚未配置。", status=503)
    tier_key = hashlib.sha256(f"{index}:{tier['quantity']}".encode()).hexdigest()
    idempotency_key = _key(client.instance_id, owner.pk, revision, tier_key)
    mapping_fingerprint = {
        "company_code": canonical_mapping["company_code"],
        "customer_code": canonical_mapping["customer_code"],
        "item_code": canonical_mapping["item_code"],
    }
    with transaction.atomic():
        try:
            # Keep the uniqueness failure inside a savepoint. Catching IntegrityError
            # directly in this transaction would leave it unusable for the lookup.
            with transaction.atomic():
                link = OwnerQuoteErpDraftLink.objects.create(
                    owner=owner, revision=revision, tier_key=tier_key, mapping=canonical_mapping,
                    idempotency_key=idempotency_key,
                )
        except IntegrityError:
            link = OwnerQuoteErpDraftLink.objects.select_for_update().get(
                owner=owner, revision=revision, tier_key=tier_key,
            )
            if {key: link.mapping.get(key) for key in mapping_fingerprint} != mapping_fingerprint:
                raise OwnerQuoteErpError("此报价档位已绑定其他 ERP 编号，不能替换映射。", status=409) from None
    return _result_for_link(link)
