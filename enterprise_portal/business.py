"""Fixed enterprise business projections and authorized batch confirmation."""
from collections import defaultdict
from hashlib import sha256
import json
import logging
from decimal import Decimal
import re
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.core import signing
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, Subquery
from django.db.models.fields.json import KeyTextTransform, KeyTransform, compile_json_path
from django.db.models.functions import JSONObject
from django.http import Http404, HttpResponse, JsonResponse, QueryDict
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from django.views.decorators.cache import never_cache
from workbench.customers.service import normalize_party_text, CustomerError

from workbench.delivery.storage import DeliveryStorageError, read_task_image, task_file_path
from workbench.models import (Customer, CustomerEvent, HumanReview, IntakeMappingRevision, OwnerSku, OwnerSkuCostEntry,
                              Product, ProductRevision, Task, TaskFile)
from workbench.sku.catalog import CatalogError, parse_decimal
from workbench.sku.unit_cost import calculate_unit_cost
from workbench.sku.fx_reference import FxReferenceError, fetch_reference_rate
from workbench.sku.duty_reference import (DutyReferenceError, lookup as lookup_duty_reference,
                                          source_info as duty_reference_source_info,
                                          unique_plain_base)
from workbench.products.query import PRODUCT_LIBRARY_STATUSES
from workbench.services import FIELD_LABELS, UploadValidationError, WorkbenchService, confirm_task_record
from workbench.views import SOURCE_LABELS, STATUS_LABELS
from .email_login import is_verified_enterprise_session
from .policy import can_view_business_workflows, capability_policy
from .product_import import new_import_token, validate_import
from .owner_sku_rates import market_dashboard
from .owner_sku_ledger import COLUMNS as LEDGER_COLUMNS, ledger_action, prepare_row
from .owner_sku_catalog import (
    OwnerSkuCatalogError,
    check_owner_sku_return_filters,
    import_owner_skus,
    new_request_key as new_owner_sku_request_key,
    owner_sku_filters,
    owner_sku_rows,
    save_owner_sku,
)
from .owner_sku_period import (PERIOD_FIELDS, PERIOD_MARKETS, list_period_months, normalize_period,
                               cross_market_sku_advice, period_context, save_period_estimate,
                               save_period_expenses)
from .market_trials import (
    MarketTrialError,
    create_trial,
    new_request_key as new_market_trial_request_key,
    record_outcome,
    link_customer_event,
    trial_customer_event_choices,
    trial_rows,
)
from .models import OwnerMarketTrial, OwnerMarketTrialOutcome

audit = logging.getLogger("tradeloom.operations.audit")
BATCH_PENDING = "awaiting_confirmation"

LIMIT = 100
PRODUCT_PAGE_SIZE = 25
BATCH_ID = re.compile(r"[A-Za-z0-9_-]{1,32}")
PRODUCT_ID = BATCH_ID
BATCH_PRODUCT_FIELDS = ("sku", "name", "category", "material", "size", "color", "missing_fields")
BATCH_EDIT_FIELDS = {
    name: Product._meta.get_field(name).max_length for name in FIELD_LABELS
}
BATCH_MISSING_LABELS = frozenset((*FIELD_LABELS.values(), "图片"))
PRODUCT_FACT_LABELS = {
    "sku": "SKU", "name": "商品名称", "category": "分类",
    "material": "材质", "size": "尺寸", "color": "颜色",
}
PRODUCT_SOURCE_LABELS = {
    **SOURCE_LABELS,
    "csv_import": "CSV 导入",
    "intake": "来源资料导入",
    "product_facts_restore_backup": "恢复前备份",
    "product_facts_restore": "资料恢复",
}
COLUMNS = {
    "products": [("sku", "SKU"), ("name", "商品名称"), ("category", "分类"), ("material", "材料"), ("size", "尺寸"), ("color", "颜色"), ("task__title", "批次")],
    "customers": [("display_name", "客户名称"), ("created_at", "创建时间"), ("updated_at", "更新时间")],
    "quotations": [("customer_name", "客户"), ("occurred_on", "报价记录日期"), ("unit_price", "来源单价数值"), ("amount", "来源金额"), ("currency", "来源币种")],
}
TITLES = {"products": "服务端批次与商品资料", "customers": "服务端客户名录", "quotations": "来源报价记录数值"}
CAPS = {"products": "business_data", "customers": "customer_data", "quotations": "quotation_data"}


def product_rows():
    latest = ProductRevision.objects.filter(product_id=OuterRef("pk")).order_by("-version")
    return Product.objects.annotate(
        version=Subquery(latest.values("version")[:1]),
        revision_status_raw=Subquery(latest.values("status")[:1]),
        source=Subquery(latest.annotate(source_key=KeyTextTransform("source", "source_refs")).values("source_key")[:1]),
        revision_updated_at=Subquery(latest.values("updated_at")[:1]),
        batch_id=F("task_id"),
        batch_title=F("task__title"),
        batch_status=F("task__status"),
    ).values(
        "id", *PRODUCT_FACT_LABELS, "missing_fields", "version", "revision_status_raw",
        "source", "revision_updated_at", "batch_id", "batch_title", "batch_status",
    )


def revision_status(raw):
    return (raw, STATUS_LABELS[raw]) if raw in PRODUCT_LIBRARY_STATUSES else ("", "未知状态")


def product_display(product, *, can_view_batch):
    product["revision_status_raw"], product["revision_status"] = revision_status(product["revision_status_raw"])
    product["batch_status"] = STATUS_LABELS.get(product["batch_status"], "未知状态")
    product["batch_url"] = (
        reverse("enterprise-batch-detail", args=[product["batch_id"]])
        if can_view_batch and BATCH_ID.fullmatch(product["batch_id"]) else ""
    )
    product["source"] = PRODUCT_SOURCE_LABELS.get(product["source"], "来源未记录")
    if product["version"] is None:
        product["revision_status"], product["source"] = "无版本", "—"
    missing = product["missing_fields"]
    product["missing_fields"] = [
        label for label in missing if isinstance(label, str) and label in BATCH_MISSING_LABELS
    ] if isinstance(missing, list) else []
    return product


def product_filters(params):
    if any(key not in {"q", "page", "state", "batch"} or len(values) != 1 for key, values in params.lists()):
        raise ValueError("商品查询参数无效。")
    q = params.get("q", "").strip()
    page = params.get("page", "1")
    state, batch = params.get("state", ""), params.get("batch", "")
    if len(q) > 120 or not re.fullmatch(r"[1-9][0-9]{0,8}", page) or any(ord(char) < 32 for char in q):
        raise ValueError("请输入 120 字以内的 SKU 或商品名称，页码须为正整数。")
    if (state and state not in PRODUCT_LIBRARY_STATUSES) or (batch and not BATCH_ID.fullmatch(batch)):
        raise ValueError("商品状态或批次筛选无效。")
    return {"q": q, "state": state, "batch": batch}, page


def product_filter_query(filters):
    return urlencode({key: value for key, value in filters.items() if value or key == "q"})


class _RevisionFact(KeyTransform):
    def as_sqlite(self, compiler, connection):
        # JSON_EXTRACT returns bare text. Keep JSONField from decoding a SKU
        # like "250" as an integer, without displaying non-string values.
        lhs, params, keys = self.preprocess_lhs(compiler, connection)
        path = compile_json_path(keys)
        return (
            f"CASE WHEN JSON_TYPE({lhs}, %s) = 'text' THEN JSON_QUOTE(JSON_EXTRACT({lhs}, %s)) END",
            (*params, path, *params, path),
        )


def product_revision_history(product_ids):
    history = ProductRevision.objects.filter(product_id__in=product_ids).order_by("product_id", "-version").annotate(
        source_key=KeyTextTransform("source", "source_refs"),
        **{f"fact_{field}": _RevisionFact(field, "snapshot") for field in PRODUCT_FACT_LABELS},
    ).values("product_id", "version", "status", "updated_at", "source_key",
             *(f"fact_{field}" for field in PRODUCT_FACT_LABELS))
    revisions = defaultdict(list)
    for row in history:
        status_raw, status_label = revision_status(row["status"])
        revisions[row["product_id"]].append({
            "version": row["version"], "updated_at": row["updated_at"],
            "status_raw": status_raw, "status_label": status_label,
            "source_label": PRODUCT_SOURCE_LABELS.get(row["source_key"], "来源未记录"),
            "facts": [(label, row[f"fact_{field}"] if isinstance(row[f"fact_{field}"], str) else "")
                      for field, label in PRODUCT_FACT_LABELS.items()],
        })
    return revisions


def _product_order_lookup(user, sku, selected, page_number=1):
    """An exact code is a lookup hint. Only the selected order supplies customer facts."""
    from .models import TradeStep

    designs = TradeStep.objects.filter(order__owner=user, kind="design", details__item=sku)
    if not sku.strip():
        designs = designs.none()
    if selected is None:
        choices = (designs.order_by("-order__updated", "order_id")
                   .values_list("order_id", "order__number").distinct())
        page = Paginator(choices, 20).get_page(page_number)
        return {"choices": page, "page_changed": page.number != page_number}
    fields = {"customer_part": "客户货号", "color": "色号或颜色样板", "width": "带宽和材质",
              "length": "单卷长度", "per_box": "每箱件数", "paper": "纸管、圆片及包装",
              "code": "单件条码", "carton_code": "外箱条码"}
    # Use the same order and exact style in one read. A later proof may reopen a seal.
    proofs = (TradeStep.objects.filter(order_id=OuterRef("order_id"), kind="proof", details__item=sku)
              .order_by("-pk").annotate(ref=JSONObject(id=F("pk"), design=F("details__design_id"),
                                                        decision=F("details__decision"))))
    links = TradeStep.objects.filter(order_id=OuterRef("order_id"), kind="lead", pk__gt=OuterRef("pk"),
                                     details__buyer_record__isnull=False).exclude(details__buyer_record="")
    row = (designs.filter(order_id=selected).order_by("-pk")
           .annotate(relinked=Exists(links), proof=Subquery(proofs.values("ref")[:1]))
           .values("pk", "order__number", "order__customer", "created", "relinked", "proof",
                   *("details__" + key for key in fields)).first())
    if row is None:
        raise Http404
    result = {"id": selected, "number": row["order__number"], "customer": row["order__customer"],
              "created": row["created"], "design_id": row["pk"], "relinked": row["relinked"]}
    if row["relinked"]:
        # The original facts remain in order history. A new seal alone cannot rebind a design.
        return result
    if proof := row["proof"]:
        result["proof_id"] = proof["id"]
        if proof["id"] <= row["pk"] or type(proof["design"]) is not int or proof["design"] != row["pk"]:
            result["proof_status"] = "与本版款式不匹配，请重新核对"
        elif proof["decision"] in ("待客户确认", "退回整改", "确认封样"):
            result["proof_status"] = proof["decision"]
        else:
            result["proof_status"] = "结论待核对"
    facts = []
    for key, label in fields.items():
        value = row["details__" + key]
        facts.append((label, value if type(value) in (str, int) else ""))
    return dict(result, facts=facts)


@require_GET
@never_cache
def product_detail(request, product_id):
    if not is_verified_enterprise_session(request):
        return redirect_to_login(request.get_full_path(), reverse("login"))
    caps = capability_policy(request.user)
    if not caps["business_data"]:
        raise PermissionDenied
    if not PRODUCT_ID.fullmatch(product_id):
        raise Http404
    params = request.GET.copy()
    selected = params.pop("sku_order", None)
    order_page = params.pop("sku_order_page", None)
    can_lookup = (caps["batch_detail"] and caps["customer_data"] and caps["quotation_data"]
                  and request.headers.get("Sec-Fetch-Site") not in {"cross-site", "same-site"})
    if (selected or order_page) and not can_lookup:
        raise PermissionDenied
    if selected and (len(selected) != 1 or not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", selected[0])):
        return JsonResponse({"detail": "订单选择无效。"}, status=400)
    if order_page and (len(order_page) != 1 or not re.fullmatch(r"[1-9][0-9]{0,8}", order_page[0])):
        return JsonResponse({"detail": "订单页码无效。"}, status=400)
    try:
        filters, page_number = product_filters(params)
    except ValueError as exc:
        return JsonResponse({"detail": str(exc)}, status=400)
    product = product_display(get_object_or_404(product_rows(), pk=product_id),
                              can_view_batch=can_view_business_workflows(request.user))
    lookup = None
    lookup_filters = params.copy()
    if can_lookup:
        requested = int(order_page[0]) if order_page else 1
        lookup = _product_order_lookup(request.user, product["sku"], selected[0] if selected else None, requested)
        if order_page:
            lookup_filters["sku_order_page"] = str(requested if selected else lookup["choices"].number)
    return render(request, "workbench/enterprise_product_detail.html", {
        "business_embed": True, "enterprise_business_pane": True, "caps": caps,
        "sku_lookup": lookup, "lookup_filters": lookup_filters,
        "product": product, "facts": [(label, product[field]) for field, label in PRODUCT_FACT_LABELS.items()],
        "revisions": product_revision_history([product_id])[product_id],
        "product_list_url": reverse("enterprise-workbench-products") + (
            "?" + product_filter_query({**filters, "page": page_number}) if params else ""
        ),
    })


def _batch_products(batch_id):
    return Product.objects.filter(task_id=batch_id).order_by("position", "pk")


def _batch_photo_files(products):
    attachments = TaskFile.objects.filter(
        task_id=OuterRef("task_id"), kind="image",
        stored_name=OuterRef("image_stored_name"), original_name=OuterRef("image_filename"),
    ).exclude(stored_name="")
    return products.annotate(
        photo_name=F("image_stored_name"),
        photo_id=Subquery(attachments.values("id")[:1]),
    )


def _reviewed_photo_hashes(batch_id, rows):
    # A later metadata edit may have no review of its own. Only follow the same product and file.
    current = {row["id"]: row for row in rows if row["photo_name"]}
    decisions = {}
    revisions = ProductRevision.objects.filter(product_id__in=current).filter(
        Q(source_refs__has_key="human_image_selection") | Q(source_refs__has_key="human_image_upload")
    ).order_by("-version").values_list("product_id", "source_refs")
    for product_id, refs in revisions:
        proof = refs.get("human_image_selection") or refs.get("human_image_upload")
        if isinstance(proof, dict) and proof.get("stored_name") == current[product_id]["photo_name"]:
            decisions.setdefault(product_id, proof)

    reviews = HumanReview.objects.filter(
        task__batch_id=batch_id, status="approved",
        pk__in=[item.get("human_review_id") for item in decisions.values()],
    ).in_bulk()
    # A missing key denotes a legacy photo without an image decision. Empty values fail closed.
    hashes = dict.fromkeys(decisions, ("", False))
    for product_id, proof in decisions.items():
        row = current[product_id]
        review = reviews.get(proof.get("human_review_id"))
        if (not review or not row["photo_id"] or proof.get("task_file_id") != row["photo_id"]
                or proof.get("original_name") != row["image_filename"]):
            continue
        metadata = review.source_conflict
        refs = metadata.get("source_refs") if isinstance(metadata, dict) else None
        if not isinstance(refs, dict) or refs.get("product_id") != product_id:
            continue
        if "upload_step_id" in proof:
            hashes[product_id] = (proof.get("sha256") or "", False)
        else:
            evidence = metadata.get("candidate_sha256")
            digest = evidence.get(row["photo_id"]) if isinstance(evidence, dict) else None
            hashes[product_id] = (digest or "", True)
    return hashes


def _check_reviewed_photos(batch_id, products):
    expected = _reviewed_photo_hashes(batch_id, products)
    for row in products:
        if row["id"] not in expected:
            continue
        try:
            actual = read_task_image(row["photo_name"], row["image_filename"])[2]
        except (DeliveryStorageError, OSError):
            actual = None
        digest, can_reselect = expected[row["id"]]
        if not actual or actual != digest:
            row["review_photo_unavailable"] = True
            row["can_reselect"] = bool(actual and can_reselect)


def _batch_confirmation_rows(products):
    latest = ProductRevision.objects.filter(product_id=OuterRef("pk")).order_by("-version")
    return products.annotate(
        version=Subquery(latest.values("version")[:1]),
        revision_updated_at=Subquery(latest.values("updated_at")[:1]),
    )


def _batch_marker(batch, products):
    rows = [
        [row["id"], row["updated_at"], row["version"], row["revision_updated_at"],
         *(row[field] for field in BATCH_PRODUCT_FIELDS)]
        for row in sorted(products, key=lambda row: row["id"])
    ]
    state = [batch["id"], batch["status"], batch["updated_at"], rows]
    return sha256(json.dumps(state, default=str, separators=(",", ":")).encode()).hexdigest()


def _batch_pending_error(products):
    if any(row.get("review_photo_unavailable") for row in products):
        return "原图缺失或与审核内容不符，请核对后重新审核。"
    if not products:
        return "批次中没有产品，无法确认。"
    if any(row["missing_fields"] != [] for row in products):
        return "仍有产品资料待补，无法确认。"
    return ""


@require_GET
@never_cache
def batch_detail(request, batch_id):
    if not is_verified_enterprise_session(request):
        return redirect_to_login(request.get_full_path(), reverse("login"))
    caps = capability_policy(request.user)
    if not caps["batch_detail"]:
        raise PermissionDenied
    if not BATCH_ID.fullmatch(batch_id) or request.GET:
        raise Http404
    batch = get_object_or_404(Task.objects.values("id", "title", "status", "updated_at"), pk=batch_id)
    can_review = caps["batch_confirm"] and batch["status"] == BATCH_PENDING
    can_edit = caps["batch_product_edit"]
    products = _batch_photo_files(_batch_products(batch_id))
    fields = ("id", "photo_name", "photo_id", "image_filename", *BATCH_PRODUCT_FIELDS)
    if can_review or can_edit:
        products = _batch_confirmation_rows(products)
        fields += ("updated_at", "version", "revision_updated_at")
    products = list(products.values(*fields))
    _check_reviewed_photos(batch_id, products)
    pending_error = _batch_pending_error(products) if can_review else ""
    marker = _batch_marker(batch, products) if can_review and not pending_error else ""
    for product in products:
        photo_name = product.pop("photo_name")
        photo_id = product.pop("photo_id")
        product.pop("image_filename")
        if photo_id and not product.get("review_photo_unavailable") and PRODUCT_ID.fullmatch(product["id"]):
            try:
                task_file_path(photo_name)
            except (DeliveryStorageError, OSError):
                pass
            else:
                product["photo_url"] = reverse("enterprise-batch-product-photo", args=[batch_id, product["id"]])
        if can_edit and PRODUCT_ID.fullmatch(product["id"]):
            product["edit_marker"] = _batch_marker(batch, [product])
            product["edit_fields"] = [
                (name, FIELD_LABELS[name], product[name], limit) for name, limit in BATCH_EDIT_FIELDS.items()
            ]
        missing = product.pop("missing_fields")
        product["has_missing"] = missing != [] or bool(product.get("review_photo_unavailable"))
        product["missing_labels"] = [
            label for label in missing if isinstance(label, str) and label in BATCH_MISSING_LABELS
        ] if isinstance(missing, list) else []
    return render(request, "workbench/enterprise_batch_detail.html", {
        "business_embed": True, "enterprise_business_pane": True,
        "batch": batch, "batch_status_label": STATUS_LABELS.get(batch["status"], "未知状态"),
        "products": products, "missing_count": sum(product["has_missing"] for product in products),
        "batch_confirmation_marker": marker,
        "can_review_photo": can_view_business_workflows(request.user),
        "batch_confirmation_error": pending_error,
        "batch_csv_available": batch["status"] == "confirmed",
    })


@require_POST
@never_cache
@csrf_protect
def batch_confirm(request, batch_id):
    if not is_verified_enterprise_session(request):
        raise PermissionDenied
    if not BATCH_ID.fullmatch(batch_id) or request.GET:
        raise Http404
    with transaction.atomic():
        caps = capability_policy(request.user)
        if not caps["batch_confirm"]:
            raise PermissionDenied
        marker = request.POST.get("marker", "")
        if (set(request.POST) - {"marker", "csrfmiddlewaretoken"} or request.FILES
                or len(request.POST.getlist("marker")) != 1 or not re.fullmatch(r"[0-9a-f]{64}", marker)):
            return HttpResponse("提交参数无效。", status=400)
        batch = get_object_or_404(
            Task.objects.select_for_update().values("id", "status", "updated_at"), pk=batch_id,
        )
        if batch["status"] == "confirmed":
            messages.info(request, "该批次已确认。")
        elif batch["status"] != BATCH_PENDING:
            messages.error(request, "该批次当前不能确认。")
        else:
            # All confirmation/update paths acquire the task before the product rows.
            batch_products = _batch_products(batch_id)
            list(batch_products.select_for_update().order_by("pk").values_list("pk", flat=True))
            products = list(_batch_confirmation_rows(_batch_photo_files(batch_products)).values(
                "id", "updated_at", "version", "revision_updated_at", *BATCH_PRODUCT_FIELDS,
                "photo_name", "photo_id", "image_filename",
            ))
            _check_reviewed_photos(batch_id, products)
            error = _batch_pending_error(products)
            if not error and marker != _batch_marker(batch, products):
                error = "批次资料已更新，请重新核对后确认。"
            if error:
                messages.error(request, error)
            else:
                confirm_task_record(batch_id, reviewer=f"enterprise_user:{request.user.pk}")
                transaction.on_commit(lambda: audit.info(
                    "batch_confirmation actor_id=%s target_id=%s decision=confirm", request.user.pk, batch_id,
                ))
                messages.success(request, "已确认全部资料。")
    return redirect("enterprise-batch-detail", batch_id=batch_id)


@require_POST
@never_cache
@csrf_protect
def batch_product_edit(request, batch_id, product_id):
    if not is_verified_enterprise_session(request):
        raise PermissionDenied
    if not BATCH_ID.fullmatch(batch_id) or not PRODUCT_ID.fullmatch(product_id) or request.GET:
        raise Http404
    with transaction.atomic():
        if not capability_policy(request.user)["batch_product_edit"]:
            raise PermissionDenied
        expected = {"marker", *BATCH_EDIT_FIELDS}
        marker = request.POST.get("marker", "")
        if (
            set(request.POST) - {"csrfmiddlewaretoken"} != expected or request.FILES
            or any(len(request.POST.getlist(field)) != 1 for field in expected)
            or not re.fullmatch(r"[0-9a-f]{64}", marker)
        ):
            return HttpResponse("提交参数无效。", status=400)
        changes = {field: request.POST[field].strip() for field in BATCH_EDIT_FIELDS}
        if any(
            len(value) > BATCH_EDIT_FIELDS[field] or "\x00" in value or (not value and field != "material")
            for field, value in changes.items()
        ):
            messages.error(request, "请填写货号、名称、品类、尺寸和颜色，并检查字段长度。")
            return redirect("enterprise-batch-detail", batch_id=batch_id)
        batch = get_object_or_404(
            Task.objects.select_for_update().values("id", "status", "updated_at"), pk=batch_id,
        )
        products = _batch_products(batch_id).filter(pk=product_id)
        get_object_or_404(products.select_for_update().only("pk"))
        product = _batch_confirmation_rows(products).values(
            "id", "updated_at", "version", "revision_updated_at", "image_stored_name", *BATCH_PRODUCT_FIELDS,
        ).get()
        if marker != _batch_marker(batch, [product]):
            messages.error(request, "批次或商品资料已更新，请重新核对后保存。")
        else:
            # The form always includes SKU. An unchanged SKU must not rematch a same-name image.
            if changes["sku"] == product["sku"] and product["image_stored_name"]:
                changes.pop("sku")
            WorkbenchService().update_product(product_id, changes, actor=f"enterprise_user:{request.user.pk}")
            transaction.on_commit(lambda: audit.info(
                "batch_product_edit actor_id=%s target_id=%s batch_id=%s", request.user.pk, product_id, batch_id,
            ))
            messages.success(request, "商品资料已保存，请重新核对并确认批次。")
    return redirect("enterprise-batch-detail", batch_id=batch_id)


@require_GET
@never_cache
def batch_product_photo(request, batch_id, product_id):
    if not is_verified_enterprise_session(request) or not capability_policy(request.user)["batch_detail"]:
        raise PermissionDenied
    if not BATCH_ID.fullmatch(batch_id) or not PRODUCT_ID.fullmatch(product_id) or request.GET:
        raise Http404
    product = get_object_or_404(
        _batch_photo_files(_batch_products(batch_id)).values("id", "photo_name", "photo_id", "image_filename"), pk=product_id,
    )
    if not product["photo_id"]:
        raise Http404
    try:
        content, mime_type, digest = read_task_image(product["photo_name"], product["image_filename"])
        expected = _reviewed_photo_hashes(batch_id, [product]).get(product_id)
        if expected is not None and digest != expected[0]:
            raise Http404
    except (DeliveryStorageError, OSError):
        raise Http404 from None
    return HttpResponse(content, content_type=mime_type, headers={
        "Content-Security-Policy": "sandbox; default-src 'none'",
        "X-Content-Type-Options": "nosniff",
    })


@require_GET
@never_cache
def batch_csv(request, batch_id):
    if not is_verified_enterprise_session(request) or not capability_policy(request.user)["batch_detail"]:
        raise PermissionDenied
    if not BATCH_ID.fullmatch(batch_id) or request.GET:
        raise Http404
    with transaction.atomic():
        batch = get_object_or_404(Task.objects.select_for_update().only("status"), pk=batch_id)
        if batch.status != "confirmed":
            return HttpResponse("请先确认全部产品资料，再导出 CSV。", status=409)
        body = WorkbenchService().export_csv(batch_id)
    response = HttpResponse(body.encode("utf-8"), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="products.csv"'
    return response


def single_value(values, value_type):
    if not isinstance(values, list) or len(values) != 1:
        return None
    item = values[0]
    if not isinstance(item, dict) or set(item) != {"state", "type", "value"} or item["state"] != "present" or item["type"] != value_type or not isinstance(item["value"], str):
        return None
    value = item["value"]
    if value_type == "decimal":
        if not re.fullmatch(r"-?(?:0|[1-9]\d{0,17})(?:\.\d{1,8})?", value):
            return None
        return format(Decimal(value), "f")
    return value if re.fullmatch(r"[A-Z]{3}", value) else None


def quotation_rows():
    latest = IntakeMappingRevision.objects.filter(
        snapshot_id=OuterRef("source_candidate__mapping_revision__snapshot_id"), candidate_type="commercial_source"
    ).order_by("-revision").values("revision")[:1]
    source = CustomerEvent.objects.filter(
        event_type="quotation", customer__merged_into__isnull=True, alias__decision="confirmed",
        alias__customer_id=F("customer_id"), source_candidate__candidate_type="commercial_source",
        source_candidate__schema_version=1, source_candidate__mapping_revision__schema_version=1,
        source_candidate__mapping_revision__candidate_type="commercial_source",
        source_candidate__mapping_revision__snapshot__status="ready",
        source_candidate__source_sha256=F("source_candidate__mapping_revision__source_sha256"),
        source_candidate__source_sha256__regex=r"^[a-f0-9]{64}$",
        source_candidate__mapping_revision__revision=Subquery(latest),
        payload=F("source_candidate__typed_payload"), payload__schema_version=1, payload__candidate_type="commercial_source",
    ).filter(source_candidate__source_sha256=F("source_candidate__mapping_revision__snapshot__source__sha256")
    ).order_by("-occurred_on", "-id").values("id", "occurred_on", customer_name=F("customer__display_name"),
        price_values=F("payload__fields__unit_price"), amount_values=F("payload__fields__amount"), currency_values=F("payload__fields__currency"),
        party_values=F("payload__fields__party_text"), alias_norm=F("alias__normalized_text"))[:LIMIT]
    rows = []
    for row in source:
        party = row["party_values"]
        if not isinstance(party, list) or len(party) != 1 or not isinstance(party[0], dict) or set(party[0]) != {"state", "type", "value"} or party[0].get("state") != "present" or party[0].get("type") != "text":
            continue
        try:
            if normalize_party_text(party[0].get("value"))[1] != row["alias_norm"]:
                continue
        except CustomerError:
            continue
        price = single_value(row["price_values"], "decimal")
        amount = single_value(row["amount_values"], "decimal")
        currency = single_value(row["currency_values"], "text")
        if not currency or (price is None and amount is None):
            continue
        if (row["price_values"] is not None and price is None) or (row["amount_values"] is not None and amount is None):
            continue
        rows.append({"id": row["id"], "customer_name": row["customer_name"], "occurred_on": row["occurred_on"],
                     "unit_price": price, "amount": amount, "currency": currency})
    return rows


@login_required
@require_GET
@never_cache
def read(request, kind, *, embedded=False):
    return _read_business(request, kind, embedded=embedded)


@require_http_methods(["GET", "POST"])
@csrf_protect
@never_cache
def products_pane(request):
    if request.method == "GET" and request.GET.get("ledger_export") == "csv":
        if not is_verified_enterprise_session(request) or not capability_policy(request.user)["batch_detail"]:
            raise PermissionDenied
        from .owner_sku_transfer import export_ledger_csv
        return export_ledger_csv(request)
    if request.method == "GET":
        return read(request, "products", embedded=True)
    if not is_verified_enterprise_session(request) or not capability_policy(request.user)["batch_detail"]:
        raise PermissionDenied
    duty_reference_submit = request.POST.get("owner_sku_duty_action", "")
    action = "duty_reference_lookup" if duty_reference_submit == "lookup" else request.POST.get("owner_sku_action", "")
    if action in {"ledger_cell", "ledger_advice", "ledger_refresh", "ledger_market", "ledger_rate", "ledger_fx",
                  "ledger_period", "ledger_expenses", "ledger_groups", "ledger_hs"}:
        return ledger_action(request, action)
    if action in {"period_expenses_save", "period_estimate_save"}:
        period_keys = {"period_market", "period_month"}
        owner_keys = {"owner_sku_q", "owner_sku_active", "owner_sku_page"}
        common = {"csrfmiddlewaretoken", "owner_sku_action"} | period_keys | owner_keys
        allowed = (common | set(PERIOD_FIELDS) if action == "period_expenses_save" else
                   common | {"period_sku_id", "period_cost_entry_id", "period_units",
                             "period_duty_rate", "period_fx_rate"})
        if (request.content_type != "application/x-www-form-urlencoded" or request.GET or request.FILES
                or set(request.POST) != allowed
                or any(len(request.POST.getlist(key)) != 1 for key in request.POST)):
            raise PermissionDenied
        try:
            check_owner_sku_return_filters(request.POST)
            if action == "period_expenses_save":
                save_period_expenses(request.user, request.POST)
                success = "本市场本月的实际费用已保存。"
            else:
                save_period_estimate(request.user, request.POST)
                success = "本市场本月的 SKU 销量估算已保存。"
            error = ""
        except OwnerSkuCatalogError as exc:
            error = str(exc)
            success = ""
        return _read_business(request, "products", embedded=True, owner_sku_params=request.POST,
                              owner_sku_period_values=request.POST,
                              owner_sku_period_error=error, owner_sku_period_success=success,
                              status=400 if error else 200)
    if action in {"unit_cost_preview", "unit_cost_preview_reference"}:
        owner_sku_keys = {"owner_sku_q", "owner_sku_active", "owner_sku_page"}
        period_keys = {"period_market", "period_month"}
        allowed = {"csrfmiddlewaretoken", "owner_sku_action", "sku_id", "duty_rate"} | owner_sku_keys
        if action == "unit_cost_preview":
            allowed.add("fx_rate")
        else:
            allowed.update({"fx_reference_token", "fx_rate"})
        fields_without_optional_controls = set(request.POST) - {"cost_entry_id", "origin"}
        if (request.content_type != "application/x-www-form-urlencoded" or request.GET or request.FILES
                or fields_without_optional_controls not in (allowed, allowed | period_keys)
                or any(len(request.POST.getlist(key)) != 1 for key in request.POST)):
            raise PermissionDenied
        sku = get_object_or_404(OwnerSku.objects.filter(owner=request.user), pk=request.POST["sku_id"])
        snapshot = OwnerSkuCostEntry.objects.filter(sku=sku).order_by("-created_at", "-id").first()
        result = None
        error = ""
        duty_text = request.POST["duty_rate"]
        fx_text = request.POST.get("fx_rate", "")
        fx_reference = None
        try:
            if snapshot is None:
                raise OwnerSkuCatalogError("该 SKU 尚无成本快照，不能测算。")
            if ("cost_entry_id" in request.POST
                    and request.POST["cost_entry_id"] != snapshot.pk):
                raise OwnerSkuCatalogError("SKU 成本快照已更新，请刷新产品页后重新测算。")
            if not snapshot.price_currency:
                raise OwnerSkuCatalogError("成本快照缺少售价币种。")
            missing = [label for field, label in (("price", "售价"), ("cost_cny", "采购价 CNY"),
                                                   ("freight_cny", "头程 CNY"), ("commission", "佣金率"))
                       if getattr(snapshot, field) is None]
            if missing:
                raise OwnerSkuCatalogError("成本快照缺少：" + "、".join(missing) + "。")
            if len(duty_text) > 64 or len(fx_text) > 64:
                raise OwnerSkuCatalogError("关税率和汇率输入不得超过 64 个字符。")
            duty = parse_decimal(duty_text, "关税率", percent=True)
            if action == "unit_cost_preview_reference":
                try:
                    fx_reference = signing.loads(request.POST["fx_reference_token"],
                                                 salt="owner-sku-fx-reference", max_age=600)
                except (signing.BadSignature, signing.SignatureExpired) as exc:
                    raise OwnerSkuCatalogError("参考汇率已失效，请重新查询。") from exc
                if (not isinstance(fx_reference, dict)
                        or fx_reference.get("owner_id") != request.user.pk
                        or fx_reference.get("sku_id") != sku.pk
                        or fx_reference.get("snapshot_id") != snapshot.pk
                        or fx_reference.get("currency") != snapshot.price_currency
                        or fx_reference.get("quote") != "CNY"):
                    raise OwnerSkuCatalogError("参考汇率与当前 SKU 成本快照不匹配，请重新查询。")
                reference_rate_text = fx_reference.get("rate", "")
                fx = parse_decimal(reference_rate_text, "参考汇率（每外币兑 CNY）")
            else:
                fx = Decimal("1") if snapshot.price_currency == "CNY" else parse_decimal(
                    fx_text, "汇率（每外币兑 CNY）")
            if duty is None:
                raise OwnerSkuCatalogError("请输入关税率。")
            if fx is None or fx <= 0:
                raise OwnerSkuCatalogError("外币汇率必须大于零。")
            commission = snapshot.commission
            if commission < 0 or commission > 1:
                raise OwnerSkuCatalogError("佣金率须在 0% 到 100% 之间。")
            values = calculate_unit_cost(price=snapshot.price, cost_cny=snapshot.cost_cny,
                                         freight_cny=snapshot.freight_cny, commission=commission,
                                         duty_rate=duty, fx_rate=fx,
                                         export_rebate_basis_cny=snapshot.export_rebate_basis_cny,
                                         export_rebate_rate=snapshot.export_rebate_rate)
            display = {key: format(value.quantize(Decimal("0.01")), "f") if value is not None else None
                       for key, value in values.items() if key in {
                           "price_cny", "duty_base", "duty_cny", "landed_cost", "commission_cny",
                           "estimated_export_rebate_cny", "net_operating_cost",
                           "profit", "bep_price"}}
            display["margin_pct"] = (format((values["margin"] * 100).quantize(Decimal("0.01")), "f")
                                     if values["margin"] is not None else None)
            display["roi_pct"] = (format((values["roi"] * 100).quantize(Decimal("0.01")), "f")
                                  if values["roi"] is not None else None)
            result = {"sku_id": sku.pk, "sku": sku.sku, "currency": snapshot.price_currency,
                      "snapshot_created_at": snapshot.created_at, "values": values, "display": display}
            if fx_reference is not None:
                result["fx_reference_rate"] = fx
                result["fx_reference_date"] = fx_reference.get("date", "")
                result["fx_reference_source"] = fx_reference.get("source", "")
        except (CatalogError, OwnerSkuCatalogError) as exc:
            error = str(exc)
        return _read_business(request, "products", embedded=True, owner_sku_cost_result=result,
                              owner_sku_cost_sku_id=request.POST["sku_id"],
                              owner_sku_cost_duty=duty_text[:64],
                              owner_sku_cost_fx=fx_text[:64], owner_sku_cost_error=error,
                              owner_sku_params=request.POST,
                              owner_sku_period_values=(request.POST if period_keys <= set(request.POST) else None),
                              status=400 if error else 200)
    if action == "duty_reference_lookup":
        owner_keys = {"owner_sku_q", "owner_sku_active", "owner_sku_page"}
        required = {"csrfmiddlewaretoken", "owner_sku_action", "owner_sku_duty_action", "sku_id",
                    "cost_entry_id", "period_market", "period_month", "duty_rate", "fx_rate"}
        allowed = required | owner_keys | {"origin"}
        if (request.content_type != "application/x-www-form-urlencoded" or request.GET or request.FILES
                or not required <= set(request.POST) or not set(request.POST) <= allowed
                or request.POST.get("owner_sku_action") != "unit_cost_preview"
                or request.POST.get("owner_sku_duty_action") != "lookup"
                or any(len(request.POST.getlist(key)) != 1 for key in request.POST)):
            raise PermissionDenied
        sku = get_object_or_404(OwnerSku.objects.filter(owner=request.user), pk=request.POST["sku_id"])
        latest_snapshot = OwnerSkuCostEntry.objects.filter(sku=sku).order_by("-created_at", "-id").first()
        reference = None
        error = ""
        try:
            if latest_snapshot is None or str(latest_snapshot.pk) != request.POST["cost_entry_id"]:
                raise DutyReferenceError("成本快照已更新，请刷新产品页后重新查询。")
            market, month = normalize_period(request.POST["period_market"], request.POST["period_month"])
            snapshot = latest_snapshot
            if snapshot is None:
                raise DutyReferenceError("最新成本快照缺少 HS 编码。")
            source, source_url = duty_reference_source_info(market, snapshot.hs_code)
            reference = {"supported": False, "market": market, "as_of": timezone.localdate().isoformat(),
                         "source": source, "source_url": source_url, "candidates": [], "warnings": [],
                         "snapshot_created_at": snapshot.created_at, "period_month": month}
            if not snapshot.hs_code:
                raise DutyReferenceError("最新成本快照缺少 HS 编码。")
            if market == "EU" and not request.POST.get("origin", "").strip():
                raise DutyReferenceError("欧盟查询前请明确填写两位字母原产地代码。")
            reference = lookup_duty_reference(code=snapshot.hs_code, market=market,
                                              origin=request.POST.get("origin", ""))
            reference["snapshot_created_at"] = snapshot.created_at
            reference["period_month"] = month
            if market == "EU":
                reference["origin"] = request.POST.get("origin", "").strip().upper()
            plain_base = unique_plain_base(reference)
            if plain_base is not None:
                reference["manual_base_suggestion"] = plain_base
        except (OwnerSkuCatalogError, DutyReferenceError) as exc:
            error = str(exc)
        return _read_business(request, "products", embedded=True, owner_sku_params=request.POST,
                              owner_sku_period_values=request.POST, owner_sku_cost_sku_id=sku.pk,
                              owner_sku_cost_duty=request.POST.get("duty_rate", "")[:64],
                              owner_sku_cost_fx=request.POST.get("fx_rate", "")[:64],
                              owner_sku_duty_reference=reference, owner_sku_duty_reference_sku_id=sku.pk,
                              owner_sku_duty_reference_error=error,
                              owner_sku_duty_reference_origin=request.POST.get("origin", "")[:2],
                              status=400 if error else 200)
    if action in {"save", "import", "ledger_catalog", "ledger_costs"}:
        if request.GET:
            raise PermissionDenied
        try:
            if action in {"ledger_catalog", "ledger_costs"}:
                from .owner_sku_transfer import import_ledger_csv
                sku_success = import_ledger_csv(request)
                return _read_business(request, "products", embedded=True, sku_success=sku_success,
                                      owner_sku_params=request.POST)
            if action == "save":
                period_keys = {"period_month", "period_market"}
                allowed = period_keys | {"csrfmiddlewaretoken", "owner_sku_action", "owner_sku_id", "request_key", "sku",
                           "variant_mm", "variant_color", "variant_process",
                           "name", "series", "sub_category", "size", "material", "active", "hs_code",
                           "price", "price_currency", "cost_cny", "freight_cny", "units", "commission",
                           "export_rebate_basis_cny", "export_rebate_rate",
                           "owner_sku_q", "owner_sku_active", "owner_sku_page"}
                if (request.content_type != "application/x-www-form-urlencoded" or request.FILES
                        or not set(request.POST) <= allowed
                        or any(len(request.POST.getlist(key)) != 1 for key in request.POST)):
                    raise OwnerSkuCatalogError("保存表单内容无效，请刷新产品资料页后重试。")
                if len(request.POST.getlist("request_key")) != 1:
                    raise OwnerSkuCatalogError("保存表单内容无效，请刷新产品资料页后重试。")
                values = request.POST.copy()
                period_values = None
                if period_keys.intersection(values):
                    if not period_keys.issubset(values):
                        raise OwnerSkuCatalogError("请重新选择目的市场和月份。")
                    normalize_period(values["period_market"], values["period_month"])
                    period_values = request.POST
                    for key in period_keys:
                        del values[key]
                check_owner_sku_return_filters(request.POST)
                saved = save_owner_sku(request.user, values)
                notice = "该保存请求已处理，本次未重复写入。" if saved["replayed"] else "SKU 已保存。"
                if values.get("variant_mm", "").strip():
                    notice += "本款编号为 " + saved["sku"].sku
                return _read_business(request, "products", embedded=True, sku_success=notice,
                                      owner_sku_params=request.POST, owner_sku_period_values=period_values)

            allowed = {"csrfmiddlewaretoken", "owner_sku_action", "sku_import_key",
                       "owner_sku_q", "owner_sku_active", "owner_sku_page"}
            files = request.FILES.getlist("sku_csv")
            if (request.content_type != "multipart/form-data" or request.GET
                    or not set(request.POST) <= allowed
                    or not {"csrfmiddlewaretoken", "owner_sku_action", "sku_import_key"} <= set(request.POST)
                    or any(len(request.POST.getlist(key)) != 1 for key in request.POST)
                    or set(request.FILES) != {"sku_csv"}
                    or len(files) != 1 or len(request.POST.getlist("sku_import_key")) != 1):
                raise OwnerSkuCatalogError("CSV 导入表单无效，请刷新产品资料页后重试。")
            upload = files[0]
            if not upload.name.lower().endswith(".csv") or upload.size > 1024 * 1024:
                raise OwnerSkuCatalogError("SKU CSV 须使用 .csv 文件，且不超过 1 MB。")
            check_owner_sku_return_filters(request.POST)
            result = import_owner_skus(request.user, upload.read(), request.POST["sku_import_key"])
            status = (f"SKU CSV 导入完成：新增 {result['added']}，更新 {result['updated']}，"
                      f"跳过 {result['skipped']}，新增成本记录 {result['cost_entries']}。")
            if result["replayed"]:
                status = "该导入请求已处理，本次未重复写入。原回执：" + status
            return _read_business(request, "products", embedded=True, sku_success=status,
                                  owner_sku_params=request.POST)
        except OwnerSkuCatalogError as exc:
            return _read_business(request, "products", embedded=True, sku_error=str(exc), status=400,
                                  owner_sku_params=request.POST)
    if action in {"market_trial_create", "market_trial_outcome"}:
        trial_filters = ""
        focus = None
        try:
            common = {"csrfmiddlewaretoken", "owner_sku_action", "request_key"}
            if (request.content_type != "application/x-www-form-urlencoded" or request.GET or request.FILES
                    or any(len(request.POST.getlist(key)) != 1 for key in request.POST)):
                raise MarketTrialError("市场试验表单无效，请刷新产品资料页后重试。")
            if "market_trial_filters" in request.POST:
                common.add("market_trial_filters")
                try:
                    trial_filters = signing.loads(request.POST["market_trial_filters"],
                                                  salt=f"market-trial-filters:{request.user.pk}")
                except signing.BadSignature:
                    raise MarketTrialError("市场试验筛选条件无效，请刷新产品资料页后重试。") from None
            if action == "market_trial_create":
                required = common | {"sku_id", "country", "cohort", "window_start", "window_end"}
                optional = {"owner_moq_confirmed", "owner_moq_quantity", "owner_moq_unit", "margin_period_month",
                            "reviewed_product_sku", "reviewed_product_version"}
                if not required.issubset(request.POST) or set(request.POST) - required - optional:
                    raise MarketTrialError("市场试验表单内容无效，请刷新产品资料页后重试。")
                trial = create_trial(request.user, request.POST)
                return _read_business(request, "products", embedded=True, market_trial_success="市场试验已保存。",
                                      trial_filters=trial_filters, trial_focus=trial.pk)
            allowed = common | {"trial_id", "stage", "occurred_on", "source_note"}
            if set(request.POST) != allowed:
                raise MarketTrialError("进展表单内容无效，请刷新产品资料页后重试。")
            if re.fullmatch(r"[0-9a-f]{32}", request.POST["trial_id"]):
                focus = request.POST["trial_id"]
            outcome = record_outcome(request.user, request.POST)
            return _read_business(request, "products", embedded=True, market_trial_success="已追加老板填写的试验进展。",
                                  trial_filters=trial_filters, trial_focus=outcome.trial_id)
        except MarketTrialError as exc:
            return _read_business(request, "products", embedded=True, market_trial_error=str(exc), status=400,
                                  trial_filters=trial_filters, trial_focus=focus)
    service = WorkbenchService()
    try:
        if request.GET or request.content_type != "multipart/form-data":
            raise UploadValidationError("请从产品资料页面上传商品表和图片。")
        task = service.create_task_from_csv(**validate_import(request, service))
    except UploadValidationError as exc:
        return _read_business(request, "products", embedded=True, import_error=str(exc))
    return redirect("enterprise-batch-detail", batch_id=task["id"])


def owner_market_trial_event_access(caps):
    return bool(caps["batch_detail"] and caps["owner_tools"] and caps["customer_insights"]
                and caps["workbook_requirement_read"])


@login_required
@require_http_methods(["GET", "POST"])
@csrf_protect
@never_cache
def owner_market_trial_events(request, trial_id):
    if not is_verified_enterprise_session(request):
        raise PermissionDenied
    caps = capability_policy(request.user)
    if not owner_market_trial_event_access(caps):
        raise PermissionDenied
    trial = OwnerMarketTrial.objects.filter(owner=request.user, pk=trial_id, sku__owner=request.user).select_related(
        "sku").first()
    if trial is None:
        raise Http404
    # Carry only the product pane's existing signed, owner-bound filters.
    params = request.POST if request.method == "POST" else request.GET
    filters = params.getlist("market_trial_filters")
    return_query = ""
    if filters:
        try:
            if len(filters) != 1:
                raise signing.BadSignature
            return_query = signing.loads(filters[0], salt=f"market-trial-filters:{request.user.pk}")
        except signing.BadSignature:
            return HttpResponse("市场试验筛选条件无效，请返回产品资料页。", status=400)
    navigation = {"trial_filters": filters[0] if filters else "", "return_query": return_query}
    if request.method == "POST":
        raw_page = request.POST.get("event_page", "1")
        if not re.fullmatch(r"[1-9][0-9]{0,4}", raw_page) or int(raw_page) > 10000:
            raise PermissionDenied
        page_number = int(raw_page)
        fields = {"csrfmiddlewaretoken", "action", "request_key", "event_id", "explanation", "event_page"}
        if filters:
            fields.add("market_trial_filters")
        if (request.content_type != "application/x-www-form-urlencoded" or request.GET or request.FILES
                or set(request.POST) != fields
                or request.POST.get("action") != "link_customer_event"
                or any(len(request.POST.getlist(key)) != 1 for key in request.POST)):
            raise PermissionDenied
        try:
            link_customer_event(request.user, trial.pk, request.POST)
        except MarketTrialError as exc:
            return _owner_market_trial_events_page(request, trial, navigation, error=str(exc),
                request_key=request.POST.get("request_key", new_market_trial_request_key()),
                selected_event=request.POST.get("event_id", ""), explanation=request.POST.get("explanation", ""),
                page_number=page_number, status=400)
        return _owner_market_trial_events_page(request, trial, navigation,
            success="已追加关联客户事件；关联理由由老板填写，此记录不证明试验导致询盘或订单。",
            page_number=page_number)
    if set(request.GET) - {"page", "market_trial_filters"} or any(len(request.GET.getlist(key)) != 1 for key in request.GET):
        return HttpResponse("查询参数无效。", status=400)
    raw_page = request.GET.get("page", "1")
    if not re.fullmatch(r"[1-9][0-9]{0,4}", raw_page) or int(raw_page) > 10000:
        return HttpResponse("页码无效。", status=400)
    return _owner_market_trial_events_page(request, trial, navigation, page_number=int(raw_page))


def _owner_market_trial_events_page(request, trial, navigation, *, error="", success="", request_key=None,
                                    selected_event="", explanation="", page_number=1, status=200):
    listing = trial_customer_event_choices(request.user, trial, page=page_number)
    return render(request, "enterprise_portal/owner_market_trial_events.html", {
        **navigation,
        "trial": trial,
        "choices": listing["choices"],
        "has_previous": listing["has_previous"],
        "has_next": listing["has_next"],
        "page_number": page_number,
        "request_key": request_key or new_market_trial_request_key(),
        "selected_event": selected_event,
        "explanation": explanation,
        "error": error,
        "success": success,
    }, status=status)


@require_POST
@csrf_protect
@never_cache
def owner_sku_fx_reference(request):
    """Fetch a reference quote only for the verified owner's latest SKU snapshot."""
    if not is_verified_enterprise_session(request) or not capability_policy(request.user)["batch_detail"]:
        raise PermissionDenied
    filter_keys = {"owner_sku_q", "owner_sku_active", "owner_sku_page"}
    period_keys = {"period_market", "period_month"}
    required = {"csrfmiddlewaretoken", "sku_id", "owner_sku_action", "owner_sku_fx_action"}
    allowed = required | filter_keys | period_keys | {"duty_rate", "fx_rate", "cost_entry_id", "origin"}
    if (request.content_type != "application/x-www-form-urlencoded" or request.GET or request.FILES
            or not required <= set(request.POST) or not set(request.POST) <= allowed
            or (bool(period_keys & set(request.POST)) and not period_keys <= set(request.POST))
            or request.POST["owner_sku_action"] != "unit_cost_preview"
            or request.POST["owner_sku_fx_action"] != "fetch_reference"
            or any(len(request.POST.getlist(key)) != 1 for key in request.POST)):
        raise PermissionDenied
    sku = get_object_or_404(OwnerSku.objects.filter(owner=request.user), pk=request.POST["sku_id"])
    snapshot = OwnerSkuCostEntry.objects.filter(sku=sku).order_by("-created_at", "-id").first()
    quote = None
    error = ""
    try:
        duty_text = request.POST.get("duty_rate", "")
        fx_text = request.POST.get("fx_rate", "")
        if len(duty_text) > 64 or len(fx_text) > 64:
            raise FxReferenceError("关税率和汇率输入不得超过 64 个字符。")
        if snapshot is None or not snapshot.price_currency:
            raise FxReferenceError("该 SKU 最新成本快照缺少售价币种。")
        if snapshot.price_currency == "CNY":
            raise FxReferenceError("售价币种为 CNY，汇率固定为 1，无需查询。")
        quote = fetch_reference_rate(snapshot.price_currency, "CNY")
        quote["token"] = signing.dumps({
            "owner_id": request.user.pk,
            "sku_id": sku.pk,
            "snapshot_id": snapshot.pk,
            "currency": snapshot.price_currency,
            "quote": "CNY",
            "rate": str(quote["rate"]),
            "date": quote["date"],
            "source": quote["source"],
        }, salt="owner-sku-fx-reference")
    except FxReferenceError as exc:
        error = str(exc)
    return _read_business(request, "products", embedded=True,
                          owner_sku_fx_reference=quote, owner_sku_fx_reference_sku_id=sku.pk,
                          owner_sku_fx_reference_error=error, owner_sku_params=request.POST,
                          owner_sku_period_values=(request.POST if period_keys <= set(request.POST) else None),
                          owner_sku_cost_sku_id=sku.pk, owner_sku_cost_duty=duty_text[:64],
                          owner_sku_cost_fx=fx_text[:64],
                          status=400 if error else 200)
def _read_business(request, kind, *, embedded, import_error="", sku_error="", sku_success="",
                   trial_filters="", trial_focus=None,
                   market_trial_error="", market_trial_success="", status=200, owner_sku_params=None,
                   owner_sku_cost_result=None, owner_sku_cost_sku_id="", owner_sku_cost_duty="",
                   owner_sku_cost_fx="", owner_sku_cost_error="", owner_sku_period_values=None,
                   owner_sku_period_error="", owner_sku_period_success="", owner_sku_fx_reference=None,
                   owner_sku_fx_reference_sku_id="", owner_sku_fx_reference_error="",
                   owner_sku_duty_reference=None, owner_sku_duty_reference_sku_id="",
                   owner_sku_duty_reference_error="", owner_sku_duty_reference_origin=""):
    if (embedded or kind == "products") and not is_verified_enterprise_session(request):
        return redirect_to_login(request.get_full_path(), reverse("login"))
    caps = capability_policy(request.user)
    if not caps[CAPS[kind]]:
        raise PermissionDenied
    page, query = None, ""
    if kind == "products":
        owner_sku_request = QueryDict("", mutable=True)
        product_request = QueryDict("", mutable=True)
        period_request = QueryDict("", mutable=True)
        owner_sku_advice_requested = False
        owner_sku_keys = {"owner_sku_q", "owner_sku_active", "owner_sku_page"}
        period_keys = {"period_market", "period_month"}
        advice_key = "owner_sku_market_advice"
        if embedded:
            params = QueryDict(trial_filters) if trial_filters else request.GET
            trial_pages = params.getlist("market_trial_page")
            trial_ids = params.getlist("market_trial_id")
            if (trial_pages or trial_ids) and not caps["batch_detail"]:
                raise PermissionDenied
            if (len(trial_pages) + len(trial_ids) > 1
                    or trial_pages and not re.fullmatch(r"[1-9][0-9]{0,8}", trial_pages[0])
                    or trial_ids and not re.fullmatch(r"[0-9a-f]{32}", trial_ids[0])):
                return JsonResponse({"detail": "市场试验查询参数无效。"}, status=400)
            advice_values = params.getlist(advice_key)
            if advice_values and advice_values != ["1"]:
                return JsonResponse({"detail": "跨市场选品建议参数无效。"}, status=400)
            owner_sku_advice_requested = bool(advice_values)
            for key, values in params.lists():
                if key in {advice_key, "market_trial_page", "market_trial_id"}:
                    continue
                target = (owner_sku_request if key in owner_sku_keys else
                          period_request if key in period_keys else product_request)
                for value in values:
                    target.appendlist(key, value)
            if owner_sku_params is not None:
                owner_sku_request = QueryDict("", mutable=True)
                for key in owner_sku_keys:
                    for value in owner_sku_params.getlist(key):
                        owner_sku_request.appendlist(key, value)
            if owner_sku_period_values is not None:
                period_request = QueryDict("", mutable=True)
                for key in period_keys:
                    for value in owner_sku_period_values.getlist(key):
                        period_request.appendlist(key, value)
        else:
            product_request = request.GET
        try:
            filters, page_number = product_filters(product_request if not import_error else QueryDict())
            owner_sku_filter_values, owner_sku_page_number = owner_sku_filters(owner_sku_request) if embedded else ({"q": "", "active": "all"}, "1")
        except ValueError as exc:
            return JsonResponse({"detail": str(exc)}, status=400)
        query, state, batch_id = filters["q"], filters["state"], filters["batch"]
        products = product_rows().order_by("-updated_at", "id")
        if query:
            products = products.filter(Q(sku__icontains=query) | Q(name__icontains=query))
        if state:
            products = products.filter(revision_status_raw=state)
        if batch_id:
            products = products.filter(task_id=batch_id)
        if not embedded:
            products = products.values(*[key for key, _ in COLUMNS[kind]])
        page = Paginator(products, PRODUCT_PAGE_SIZE).get_page(page_number)
        rows = page.object_list
        if embedded:
            can_view_batch = can_view_business_workflows(request.user)
            batch_choices = Task.objects.filter(Exists(Product.objects.filter(task_id=OuterRef("pk")))).values(
                "id", "title",
            ).order_by("title", "id")
            detail_query = product_filter_query({**filters, "page": page.number})
            owner_sku_query_values = {
                **{key: value for key, value in filters.items() if value or key == "q"},
                "page": page.number,
                "owner_sku_q": owner_sku_filter_values["q"],
                "owner_sku_active": owner_sku_filter_values["active"],
                "owner_sku_page": owner_sku_page_number,
            }
            owner_sku_rows_page, owner_sku_page = (
                owner_sku_rows(request.user, query=owner_sku_filter_values["q"],
                    active=owner_sku_filter_values["active"], page=owner_sku_page_number)
                if caps["batch_detail"] else ([], None)
            )
            # The official lookup can finish after another edit. Bind it to the snapshot on this page.
            if owner_sku_duty_reference and not owner_sku_duty_reference_error:
                history = next((row["cost_history"] for row in owner_sku_rows_page
                                if row["sku"].pk == owner_sku_duty_reference_sku_id), None)
                if not history or str(history[0].pk) != request.POST.get("cost_entry_id"):
                    owner_sku_duty_reference = None
                    owner_sku_duty_reference_error = "成本快照已更新，请核对当前税则编码后重新查询。"
                    if history is None:
                        sku_error = "原 SKU 已不在当前列表，请重新选择后查询税则。"
                    status = 400
            period_market = ((owner_sku_period_values or period_request).get("period_market", "").strip().upper())
            period_month = ((owner_sku_period_values or period_request).get("period_month", "").strip()
                            or timezone.localdate().strftime("%Y-%m"))
            period_query_values = {"period_month": period_month}
            if period_market:
                period_query_values["period_market"] = period_market
            owner_sku_query_values.update(period_query_values)
            owner_sku_period = None
            period_error = owner_sku_period_error
            period_is_valid = False
            try:
                normalize_period(period_market or "US", period_month)
                period_is_valid = True
                if period_market:
                    owner_sku_period = period_context(request.user, period_market, period_month)
            except OwnerSkuCatalogError as exc:
                period_error = period_error or str(exc)
            if owner_sku_period is None:
                owner_sku_period = {"market": period_market, "month": period_month, "period": None,
                    "expenses": {"ad_spend_cny": None, "returns_cny": None,
                                 "shop_fee_cny": None, "other_cny": None},
                    "expense_labels": {"ad_spend_cny": "广告花费", "returns_cny": "退货损失",
                                       "shop_fee_cny": "店铺月费", "other_cny": "其他费用"},
                    "units": None,
                    "estimates": [], "revenue_cny": None, "gross_profit_cny": None,
                    "known_expense_total": None, "net_upper_bound_cny": None, "net_estimate_cny": None,
                    "missing_expenses": [], "has_estimates": False, "has_expense": False,
                    "markets": PERIOD_MARKETS, "months": list_period_months(request.user, period_market)}
            owner_sku_advice = None
            if owner_sku_advice_requested and period_is_valid and period_market:
                owner_sku_advice = cross_market_sku_advice(request.user, period_market, period_month)
            owner_sku_advice_url = ""
            if period_market and period_is_valid:
                owner_sku_advice_url = reverse("enterprise-workbench-products") + "?" + urlencode({
                    **owner_sku_query_values, "owner_sku_market_advice": "1"})
            estimate_map = {row["sku"].pk: row for row in owner_sku_period["estimates"]}
            for row in owner_sku_rows_page:
                row["period_estimate"] = estimate_map.get(row["sku"].pk)
                row["period_estimate_matches_current"] = bool(
                    row["period_estimate"] and row["cost_history"]
                    and row["period_estimate"]["cost_entry_id"] == row["cost_history"][0].pk)
                prepare_row(row, period_market, period_month)
            owner_sku_period["expense_rows"] = [
                {"field": field, "label": owner_sku_period["expense_labels"][field],
                 "value": owner_sku_period["expenses"][field],
                 "form_value": ((owner_sku_period_values or {}).get(field)
                                if period_error and owner_sku_period_values is not None
                                else owner_sku_period["expenses"][field])}
                for field in PERIOD_FIELDS
            ]
            owner_sku_period["month_links"] = [
                {"month": month, "url": reverse("enterprise-workbench-products") + "?" + urlencode({
                    **owner_sku_query_values, "period_market": period_market, "period_month": month})}
                for month in owner_sku_period["months"]
            ] if period_market else []
            owner_sku_prev_query = urlencode({**owner_sku_query_values,
                "owner_sku_page": owner_sku_page.previous_page_number() if owner_sku_page and owner_sku_page.has_previous() else 1})
            owner_sku_next_query = urlencode({**owner_sku_query_values,
                "owner_sku_page": owner_sku_page.next_page_number() if owner_sku_page and owner_sku_page.has_next() else 1})
            trial_query = urlencode({**owner_sku_query_values, **({advice_key: "1"} if owner_sku_advice_requested else {})})
            histories = product_revision_history([product["id"] for product in rows])
            for product in rows:
                product_display(product, can_view_batch=can_view_batch)
                product["revisions"] = histories.get(product["id"], [])
                if PRODUCT_ID.fullmatch(product["id"]):
                    product["detail_url"] = (
                        reverse("enterprise-workbench-product-detail", args=[product["id"]]) + "?" + detail_query
                    )
            return render(request, "workbench/products.html", {
                "business_embed": True,
                "enterprise_business_pane": True,
                "product_pane_url": reverse("enterprise-workbench-products"),
                "trade_state_url": reverse("enterprise-workbench-products-trade-state") if embedded else "",
                "trade_sync_url": reverse("enterprise-workbench-products-trade-sync") if embedded else "",
                "product_import_token": new_import_token(request.user) if caps["batch_detail"] else "",
                "product_import_error": import_error,
                "caps": caps,
                "dashboard": market_dashboard(request.user, period_market, period_month,
                                              {row["sku"].pk for row in owner_sku_rows_page})
                if caps["batch_detail"] else None,
                "ledger_columns": LEDGER_COLUMNS,
                "owner_sku_rows": owner_sku_rows_page,
                "owner_sku_page": owner_sku_page,
                "owner_sku_filters": owner_sku_filter_values,
                "owner_sku_prev_query": owner_sku_prev_query,
                "owner_sku_next_query": owner_sku_next_query,
                "owner_sku_request_key": new_owner_sku_request_key(),
                "owner_sku_import_key": new_owner_sku_request_key(),
                "owner_sku_error": sku_error,
                "owner_sku_success": sku_success,
                "owner_sku_cost_result": owner_sku_cost_result,
                "owner_sku_cost_sku_id": owner_sku_cost_sku_id,
                "owner_sku_cost_duty": owner_sku_cost_duty,
                "owner_sku_cost_fx": owner_sku_cost_fx,
                "owner_sku_cost_error": owner_sku_cost_error,
                "owner_sku_period": owner_sku_period,
                "owner_sku_period_values": owner_sku_period_values or period_request,
                "owner_sku_period_sku_id": ((owner_sku_period_values or {}).get("period_sku_id", "")),
                "owner_sku_period_form_values": {item["field"]: item["form_value"]
                                                  for item in owner_sku_period["expense_rows"]},
                "owner_sku_period_error": period_error,
                "owner_sku_period_success": owner_sku_period_success,
                "owner_sku_advice_requested": owner_sku_advice_requested,
                "owner_sku_advice": owner_sku_advice,
                "owner_sku_advice_url": owner_sku_advice_url,
                "owner_sku_fx_reference": owner_sku_fx_reference,
                "owner_sku_fx_reference_sku_id": owner_sku_fx_reference_sku_id,
                "owner_sku_fx_reference_error": owner_sku_fx_reference_error,
                "owner_sku_duty_reference": owner_sku_duty_reference,
                "owner_sku_duty_reference_sku_id": owner_sku_duty_reference_sku_id,
                "owner_sku_duty_reference_error": owner_sku_duty_reference_error,
                "owner_sku_duty_reference_origin": owner_sku_duty_reference_origin,
                "owner_market_trial_rows": trial_rows(request.user,
                    page=params.get("market_trial_page", "1"), focus_id=trial_focus or params.get("market_trial_id"),
                    include_customer_events=owner_market_trial_event_access(caps)) if caps["batch_detail"] else [],
                "owner_market_trial_query": trial_query,
                "owner_market_trial_filters": signing.dumps(trial_query, salt=f"market-trial-filters:{request.user.pk}",
                                                           compress=True) if caps["batch_detail"] and period_is_valid else "",
                "owner_market_trial_follow_anchor": request.method == "GET" and not trial_ids,
                "owner_market_trial_event_access": owner_market_trial_event_access(caps),
                "owner_market_trial_request_key": new_market_trial_request_key(),
                "owner_market_trial_error": market_trial_error,
                "owner_market_trial_success": market_trial_success,
                "owner_market_trial_stages": [
                    {"value": key, "label": label} for key, label in OwnerMarketTrialOutcome.Stage.choices
                ],
                "owner_sku_trial_choices": owner_sku_rows_page,
                "products": rows,
                "product_page": page,
                "result_count": page.paginator.count,
                "filters": filters,
                "page_query": product_filter_query(filters),
                "status_options": [{"value": status, "label": STATUS_LABELS[status]} for status in PRODUCT_LIBRARY_STATUSES],
                "batch_options": [{"id": batch["id"], "label": f'{batch["title"]} · {batch["id"][:8]}'} for batch in batch_choices
                                  if BATCH_ID.fullmatch(batch["id"])],
                "empty_library": not any(filters.values()) and not page.paginator.count,
            }, status=400 if (import_error or period_error) else status)
        batches = [] if query else list(Task.objects.order_by("-created_at", "id").values(
            "id", "title", "mode", "status", "created_at"
        )[:LIMIT])
    elif request.GET:
        return JsonResponse({"detail": "此入口只接受固定只读查询。"}, status=400)
    elif kind == "customers":
        rows = list(Customer.objects.filter(merged_into__isnull=True).order_by("display_name", "id").values("id", *[key for key, _ in COLUMNS[kind]])[:LIMIT])
        batches = []
    else:
        rows, batches = quotation_rows(), []
    return render(request, "enterprise_portal/business.html", {"title": TITLES[kind], "kind": kind, "caps": caps,
        "columns": [label for _, label in COLUMNS[kind]], "rows": [[row.get(key) for key, _ in COLUMNS[kind]] for row in rows],
        "batches": batches, "limit": LIMIT, "page": page, "query": query,
        "can_create_workflow": bool(batches) and is_verified_enterprise_session(request) and can_view_business_workflows(request.user)})
