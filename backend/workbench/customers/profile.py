"""客户档案的校验与写入。

档案属于可人工修订的主数据，和 `Customer` / `CustomerAlias` 承载的身份归并分开：
身份对象参与事件外键与合并，档案只放联系方式、商务属性与运营标记。
"""

from __future__ import annotations

import re
from datetime import date

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from workbench.models import (
    Customer,
    CustomerAction,
    CustomerAlias,
    CustomerAliasDecision,
    CustomerContact,
    CustomerEvent,
    CustomerMerge,
    CustomerMetricSnapshot,
    CustomerPrediction,
    CustomerProfile,
)

from .service import CustomerError, customer_family_ids, normalize_party_text


TEXT_LIMITS = {
    "name_en": 200,
    "short_name": 80,
    "country": 80,
    "region": 80,
    "timezone": 64,
    "language": 32,
    "website": 300,
    "main_email": 254,
    "main_phone": 64,
    "whatsapp": 64,
    "address": 500,
    "source_channel": 64,
    "owner": 64,
    "currency": 8,
    "payment_terms": 120,
    "tax_id": 64,
}
NOTES_LIMIT = 2000
MAX_TAGS = 20
TAG_LIMIT = 24

GRADE_VALUES = {choice.value for choice in CustomerProfile.Grade}
STATUS_VALUES = {choice.value for choice in CustomerProfile.Status}

WEBSITE_RE = re.compile(
    r"^(https?://)?([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}(:\d{1,5})?(/\S*)?$"
)
PHONE_RE = re.compile(r"^[0-9+()\-.\s]{3,40}$")
TAG_SPLIT_RE = re.compile(r"[,，、;；\n]+")

PROFILE_FORM_DEFAULTS = {
    **{field: "" for field in TEXT_LIMITS},
    "grade": "",
    "status": CustomerProfile.Status.ACTIVE,
    "tags": "",
    "notes": "",
}


class DuplicateCustomer(Exception):
    """同名客户已存在；带上既有客户，方便页面直接给出跳转。"""

    def __init__(self, customer: Customer):
        self.customer = customer
        super().__init__(customer.pk)


class CustomerDeleteBlocked(Exception):
    """客户已经带有业务痕迹时拒绝删除，避免破坏 append-only 证据链。"""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def _text(value: object, limit: int) -> str:
    text = value.strip() if isinstance(value, str) else ""
    return text[:limit]


def clean_tags(raw: object) -> tuple[list[str], str | None]:
    if not isinstance(raw, str):
        return [], None
    tags: list[str] = []
    for part in TAG_SPLIT_RE.split(raw):
        tag = part.strip()
        if tag and tag not in tags:
            tags.append(tag)
    if len(tags) > MAX_TAGS:
        return tags[:MAX_TAGS], f"最多 {MAX_TAGS} 个标签"
    for tag in tags:
        if len(tag) > TAG_LIMIT:
            return tags, f"单个标签最多 {TAG_LIMIT} 个字符"
    return tags, None


def tags_text(tags: object) -> str:
    if not isinstance(tags, list):
        return ""
    return "、".join(str(tag) for tag in tags)


def clean_profile(data) -> tuple[dict, dict[str, str]]:
    """把表单数据清洗成模型字段；返回 (values, errors)。"""
    values: dict[str, object] = {}
    errors: dict[str, str] = {}

    for field, limit in TEXT_LIMITS.items():
        text = _text(data.get(field), limit)
        if isinstance(data.get(field), str) and len(data.get(field).strip()) > limit:
            errors[field] = f"最多 {limit} 个字符"
        values[field] = text

    notes = data.get("notes")
    notes_text = notes.strip() if isinstance(notes, str) else ""
    if len(notes_text) > NOTES_LIMIT:
        errors["notes"] = f"最多 {NOTES_LIMIT} 个字符"
        notes_text = notes_text[:NOTES_LIMIT]
    values["notes"] = notes_text

    grade = data.get("grade") if isinstance(data.get("grade"), str) else ""
    grade = grade.strip()
    if grade and grade not in GRADE_VALUES:
        errors["grade"] = "客户等级只能是 A / B / C"
        grade = ""
    values["grade"] = grade

    status = data.get("status") if isinstance(data.get("status"), str) else ""
    status = status.strip() or CustomerProfile.Status.ACTIVE
    if status not in STATUS_VALUES:
        errors["status"] = "客户状态无效"
        status = CustomerProfile.Status.ACTIVE
    values["status"] = status

    tags, tag_error = clean_tags(data.get("tags"))
    if tag_error:
        errors["tags"] = tag_error
    values["tags"] = tags

    email = str(values["main_email"])
    if email:
        try:
            validate_email(email)
        except ValidationError:
            errors["main_email"] = "邮箱格式不正确"

    website = str(values["website"])
    if website and not WEBSITE_RE.match(website):
        errors["website"] = "网站格式应为 example.com 或 https://example.com"

    for field in ("main_phone", "whatsapp"):
        phone = str(values[field])
        if phone and not PHONE_RE.match(phone):
            errors[field] = "电话只能包含数字、空格与 + - ( ) ."

    return values, errors


def save_profile(customer: Customer, values: dict) -> CustomerProfile:
    profile, _ = CustomerProfile.objects.update_or_create(customer=customer, defaults=values)
    return profile


def rename_customer(customer: Customer, display_name: str) -> Customer:
    """改客户显示名。

    只改展示名，不新增也不改派别名：单据里的历史写法仍按已确认别名归户，
    身份归并继续由别名与合并记录承担，避免改名破坏 append-only 的归户证据。
    """
    raw, normalized = normalize_party_text(display_name)
    if raw == customer.display_name:
        return customer

    duplicate = (
        Customer.objects.filter(display_name__iexact=raw)
        .exclude(pk=customer.pk)
        .first()
    )
    if duplicate is not None:
        raise DuplicateCustomer(duplicate)

    alias = CustomerAlias.objects.filter(normalized_text=normalized).first()
    if (
        alias is not None
        and alias.customer_id != customer.pk
        and alias.decision == CustomerAlias.Decision.CONFIRMED
    ):
        raise DuplicateCustomer(alias.customer)

    customer.display_name = raw
    customer.save(update_fields=["display_name", "updated_at"])
    return customer


def create_customer(display_name: str, values: dict, *, actor: str = "local_workbench") -> Customer:
    """人工建档：建客户 + 档案，并把名称登记为已确认别名，后续单据同名事件可直接归户。"""
    raw, normalized = normalize_party_text(display_name)
    with transaction.atomic():
        alias = (
            CustomerAlias.objects.select_for_update()
            .filter(normalized_text=normalized)
            .first()
        )
        if alias is not None and alias.decision == CustomerAlias.Decision.CONFIRMED:
            raise DuplicateCustomer(alias.customer)
        duplicate = Customer.objects.filter(display_name__iexact=raw).first()
        if duplicate is not None:
            raise DuplicateCustomer(duplicate)

        customer = Customer.objects.create(display_name=raw)
        CustomerProfile.objects.create(customer=customer, **values)

        if alias is None:
            alias = CustomerAlias.objects.create(
                customer=customer,
                raw_text=raw,
                normalized_text=normalized,
                decision=CustomerAlias.Decision.CONFIRMED,
            )
            CustomerAliasDecision.objects.create(
                alias=alias,
                to_customer=customer,
                decision=CustomerAliasDecision.Kind.CONFIRMED,
                note="人工建档",
                actor=actor,
            )
        else:
            previous = alias.customer
            alias.customer = customer
            alias.decision = CustomerAlias.Decision.CONFIRMED
            alias.save(update_fields=["customer", "decision", "updated_at"])
            CustomerAliasDecision.objects.create(
                alias=alias,
                from_customer=previous,
                to_customer=customer,
                decision=CustomerAliasDecision.Kind.CONFIRMED,
                note="人工建档确认",
                actor=actor,
            )
    return customer


def _contact_text(value: object, limit: int, error: str = "") -> str:
    """清洗单行文本；给了 error 就在超长时报错，而不是把尾部悄悄切掉。"""
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if error and len(text) > limit:
        raise CustomerError(error)
    return text[:limit]


def _contact_values(data) -> dict:
    """联系人的字段清洗；新增与编辑共用，避免两套校验漂移。"""
    name = _contact_text(data.get("name"), 120, "contact_name_too_long")
    if not name:
        raise CustomerError("contact_name_required")
    email = _contact_text(data.get("email"), 254, "contact_email_too_long")
    if email:
        try:
            validate_email(email)
        except ValidationError:
            raise CustomerError("contact_email_invalid") from None
    phone = _contact_text(data.get("phone"), 64, "contact_phone_too_long")
    if phone and not PHONE_RE.match(phone):
        raise CustomerError("contact_phone_invalid")
    return {
        "name": name,
        "title": _contact_text(data.get("title"), 120, "contact_title_too_long"),
        "email": email,
        "phone": phone,
        "notes": _contact_text(data.get("notes"), 300, "contact_notes_too_long"),
    }


def add_contact(customer: Customer, data) -> CustomerContact:
    values = _contact_values(data)
    with transaction.atomic():
        has_contact = CustomerContact.objects.filter(customer=customer).exists()
        is_primary = bool(data.get("is_primary")) or not has_contact
        if is_primary:
            CustomerContact.objects.filter(customer=customer, is_primary=True).update(is_primary=False)
        return CustomerContact.objects.create(
            customer=customer,
            is_primary=is_primary,
            **values,
        )


def update_contact(customer: Customer, contact_id: str, data) -> CustomerContact:
    values = _contact_values(data)
    with transaction.atomic():
        contact = CustomerContact.objects.filter(pk=contact_id, customer=customer).first()
        if contact is None:
            raise CustomerError("contact_not_found", 404)
        wants_primary = bool(data.get("is_primary"))
        if contact.is_primary and not wants_primary:
            # 主联系人是「恰好一位」的不变量：取消勾选前必须已经有别的联系人接任，
            # 否则客户会落到一个主联系人都没有的状态。
            if not CustomerContact.objects.filter(customer=customer, is_primary=True).exclude(
                pk=contact.pk
            ).exists():
                raise CustomerError("contact_primary_required")
        if wants_primary and not contact.is_primary:
            CustomerContact.objects.filter(customer=customer, is_primary=True).update(is_primary=False)
        for field, value in values.items():
            setattr(contact, field, value)
        contact.is_primary = wants_primary
        contact.save(update_fields=[*values.keys(), "is_primary", "updated_at"])
        return contact


FOLLOW_UP_CHANNELS = {choice.value for choice in CustomerAction.Channel}
FOLLOW_UP_SUMMARY_LIMIT = 2000


def add_follow_up(customer: Customer, data) -> CustomerAction:
    """记一条人工跟进，写入 CustomerAction（origin=logged）。

    写错不改旧记录，补一条新的说明。若指定了要关闭的建议，同事务内把那条
    规则建议置为 completed，让「建议 → 跟进 → 关闭」一次完成。
    """
    raw_date = data.get("happened_on")
    if isinstance(raw_date, str) and raw_date.strip():
        try:
            happened_on = date.fromisoformat(raw_date.strip())
        except ValueError:
            raise CustomerError("followup_date_invalid") from None
    else:
        happened_on = timezone.localdate()
    # 沟通日期记的是已经发生的事实；未来计划属于「下次跟进」，不能混进历史。
    if happened_on > timezone.localdate():
        raise CustomerError("followup_date_future")

    summary = _contact_text(
        data.get("summary"), FOLLOW_UP_SUMMARY_LIMIT, "followup_summary_too_long"
    )
    if not summary:
        raise CustomerError("followup_summary_required")

    channel = data.get("channel") if isinstance(data.get("channel"), str) else ""
    if channel not in FOLLOW_UP_CHANNELS:
        channel = CustomerAction.Channel.OTHER

    next_on = None
    raw_next = data.get("next_follow_up_on")
    if isinstance(raw_next, str) and raw_next.strip():
        try:
            next_on = date.fromisoformat(raw_next.strip())
        except ValueError:
            raise CustomerError("followup_next_date_invalid") from None

    raw_resolves = data.get("resolves_action")
    resolves_id = raw_resolves.strip() if isinstance(raw_resolves, str) else ""

    with transaction.atomic():
        target = None
        if resolves_id:
            family_ids = customer_family_ids(customer)
            target = (
                CustomerAction.objects.select_for_update()
                .filter(
                    pk=resolves_id,
                    customer_id__in=family_ids,
                    origin=CustomerAction.Origin.RULE,
                    status__in=[
                        CustomerAction.Status.SUGGESTED,
                        CustomerAction.Status.ACCEPTED,
                    ],
                )
                .first()
            )
            if target is None:
                raise CustomerError("followup_resolves_invalid")

        action = CustomerAction.objects.create(
            customer=customer,
            prediction=None,
            origin=CustomerAction.Origin.LOGGED,
            action_type=CustomerAction.Kind.FOLLOW_UP,
            suggestion=summary,
            happened_on=happened_on,
            channel=channel,
            due_on=next_on,
            resolves=target,
            status=CustomerAction.Status.COMPLETED,
            decided_at=timezone.now(),
        )
        if target is not None:
            note = f"已由 {happened_on.isoformat()} 的跟进记录关闭"
            target.status = CustomerAction.Status.COMPLETED
            target.decided_at = timezone.now()
            target.note = f"{target.note}\n{note}".strip() if target.note else note
            target.save(update_fields=["status", "decided_at", "note", "updated_at"])
        return action


def set_status(customer: Customer, status: str) -> CustomerProfile:
    """快捷改状态；档案尚未建立时按默认值补一条。"""
    if status not in STATUS_VALUES:
        raise CustomerError("invalid_status")
    profile, _ = CustomerProfile.objects.update_or_create(
        customer=customer, defaults={"status": status}
    )
    return profile


def delete_contact(customer: Customer, contact_id: str) -> bool:
    """删除联系人；若删掉的是主联系人，把最早建的联系人接任，避免主联系人空缺。"""
    with transaction.atomic():
        contact = CustomerContact.objects.filter(pk=contact_id, customer=customer).first()
        if contact is None:
            return False
        was_primary = contact.is_primary
        contact.delete()
        if was_primary:
            successor = (
                CustomerContact.objects.filter(customer=customer, is_primary=False)
                .order_by("created_at", "id")
                .first()
            )
            if successor is not None:
                successor.is_primary = True
                successor.save(update_fields=["is_primary", "updated_at"])
        return True


def set_primary_contact(customer: Customer, contact_id: str) -> CustomerContact:
    with transaction.atomic():
        contact = CustomerContact.objects.filter(pk=contact_id, customer=customer).first()
        if contact is None:
            raise CustomerError("contact_not_found", 404)
        if not contact.is_primary:
            CustomerContact.objects.filter(customer=customer, is_primary=True).update(is_primary=False)
            contact.is_primary = True
            contact.save(update_fields=["is_primary", "updated_at"])
        return contact


def delete_customer(customer: Customer) -> None:
    """删除误建的客户档案。

    只允许删「没有业务痕迹」的客户：一旦有入账事件、参与过合并、或名下有被改派的别名，
    这些记录都是 append-only 证据链的一部分（外键都是 PROTECT），删除会破坏可追溯性，
    因此这里显式拒绝并说明原因，而不是让 Django 抛 ProtectedError。
    档案、联系人、自身建档别名与推测缓存都属于该客户私有数据，随客户一并清除。
    """
    if CustomerEvent.objects.filter(customer=customer).exists():
        raise CustomerDeleteBlocked(
            "has_events", "该客户已有入账事件，不能删除。如需停用，请把客户状态改为「沉默」或「黑名单」。"
        )
    if CustomerMerge.objects.filter(Q(source_customer=customer) | Q(target_customer=customer)).exists():
        raise CustomerDeleteBlocked(
            "merged", "该客户参与过客户合并，合并记录需要保留，不能删除。"
        )

    reassigned = (
        CustomerAliasDecision.objects.filter(alias__customer=customer)
        .exclude(from_customer__isnull=True)
        .exclude(from_customer=customer)
        .exists()
        or CustomerAliasDecision.objects.filter(from_customer=customer).exists()
    )
    if reassigned:
        raise CustomerDeleteBlocked(
            "alias_reassigned", "该客户名下的别名发生过改派，别名历史需要保留，不能删除。"
        )

    with transaction.atomic():
        CustomerAction.objects.filter(customer=customer).delete()
        CustomerPrediction.objects.filter(customer=customer).delete()
        # 追加型记录（指标快照、别名决策）在模型层禁止 delete()；
        # 它们是该客户私有的派生缓存，客户本身被删除时随之一并清除，走 raw delete 绕过守卫。
        for queryset in (
            CustomerMetricSnapshot.objects.filter(customer=customer),
            CustomerAliasDecision.objects.filter(
                Q(alias__customer=customer) | Q(to_customer=customer)
            ),
        ):
            queryset._raw_delete(queryset.db)
        CustomerAlias.objects.filter(customer=customer).delete()
        CustomerContact.objects.filter(customer=customer).delete()
        CustomerProfile.objects.filter(customer=customer).delete()
        customer.delete()
