"""Owner-private SKU and cost ledger service for the split products pane."""
from __future__ import annotations

from decimal import Decimal
from hashlib import sha256
from itertools import islice
from unicodedata import normalize
import json
import re
from uuid import uuid4

from django.db import IntegrityError, transaction
from django.http import QueryDict
from django.core.paginator import Paginator
from django.db.models import F, Q, Window
from django.db.models.functions import RowNumber

from workbench.models import OwnerSku, OwnerSkuCostEntry, OwnerSkuImport, OwnerSkuMutation
from workbench.sku.catalog import (
    COST_DECIMAL_FIELDS,
    TEXT_FIELDS,
    CatalogError,
    clean_sku,
    normalize_text,
    parse_csv,
    parse_decimal,
    truthy_active,
)

CSV_MAX_BYTES = 1024 * 1024
CSV_MAX_ROWS = 1000
_REQUEST_KEY = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_COST_TEXT = ("hs_code", "price_currency")
_REBATE_FIELDS = ("export_rebate_basis_cny", "export_rebate_rate")
_COST_FIELDS = (*COST_DECIMAL_FIELDS, *_COST_TEXT, *_REBATE_FIELDS)
_TEXT_LIMITS = {"name": 300, "series": 200, "sub_category": 200, "size": 120, "material": 300}
_COST_LIMITS = {"hs_code": 40, "price_currency": 3}
OWNER_SKU_PAGE_SIZE = 25
_OWNER_SKU_PAGE = re.compile(r"^[1-9][0-9]{0,8}$")


class OwnerSkuCatalogError(ValueError):
    """Validated owner SKU request rejected without changing catalog data."""


def new_request_key() -> str:
    return uuid4().hex


def _request_key(value):
    key = str(value or "").strip()
    if not _REQUEST_KEY.fullmatch(key):
        raise OwnerSkuCatalogError("表单已失效，请刷新产品资料页后重试。")
    return key


def _normalize_cost_patch(raw, *, line_number=None):
    prefix = f"CSV 第 {line_number} 行" if line_number is not None else ""
    result = {}
    for field in COST_DECIMAL_FIELDS:
        label = {"price": "售价", "cost_cny": "采购价 CNY", "freight_cny": "头程 CNY",
                 "units": "预估月销", "commission": "佣金率"}[field]
        value = raw.get(field)
        if value is None or not str(value).strip():
            result[field] = None
            continue
        try:
            result[field] = parse_decimal(value, f"{prefix}{label}", percent=field == "commission")
        except CatalogError as exc:
            raise OwnerSkuCatalogError(str(exc)) from exc
    for field in _COST_TEXT:
        value = normalize_text(raw.get(field))
        if field == "hs_code" and value and len(value) > _COST_LIMITS[field]:
            raise OwnerSkuCatalogError(f"{prefix}HS 编码不能超过 {_COST_LIMITS[field]} 个字符。")
        if field == "price_currency" and value:
            value = value.upper()
            if not _CURRENCY.fullmatch(value):
                raise OwnerSkuCatalogError(f"{prefix}币种必须使用三个大写字母代码。")
        result[field] = value
    rebate_keys = {field for field in _REBATE_FIELDS if field in raw}
    if rebate_keys:
        raw_basis = raw.get("export_rebate_basis_cny")
        raw_rate = raw.get("export_rebate_rate")
        basis_text = str(raw_basis).strip() if raw_basis is not None else ""
        rate_text = str(raw_rate).strip() if raw_rate is not None else ""
        if bool(basis_text) != bool(rate_text):
            raise OwnerSkuCatalogError(f"{prefix}出口退税估算须同时填写免税计税基数和退税率。")
        if basis_text:
            try:
                basis = parse_decimal(basis_text, f"{prefix}出口退税免税计税基数 CNY")
                rate = parse_decimal(rate_text, f"{prefix}出口退税估算率", percent=True)
            except CatalogError as exc:
                raise OwnerSkuCatalogError(str(exc)) from exc
            if rate > 1:
                raise OwnerSkuCatalogError(f"{prefix}出口退税估算率须在 0% 到 100% 之间。")
            result.update({"export_rebate_basis_cny": basis, "export_rebate_rate": rate})
    return result


def _cost_supplied(values):
    return any(value is not None for value in values.values())


def _snapshot(sku, patch, *, request_key, source, payload_digest):
    previous = OwnerSkuCostEntry.objects.filter(sku=sku).order_by("-created_at", "-id").first()
    snapshot = {
        field: getattr(previous, field) if previous is not None else ("" if field in _COST_TEXT else None)
        for field in _COST_FIELDS
    }
    for field, value in patch.items():
        if value is not None:
            snapshot[field] = value
    return OwnerSkuCostEntry.objects.create(
        sku=sku, request_key=request_key, payload_digest=payload_digest,
        source=source, **snapshot,
    )


def _digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return sha256(encoded).hexdigest()


def _prepare_csv(content):
    if not content or len(content) > CSV_MAX_BYTES:
        raise OwnerSkuCatalogError("SKU CSV 必须为非空文件，且不超过 1 MB。")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise OwnerSkuCatalogError("SKU CSV 请保存为 UTF-8 编码。") from exc
    try:
        records, skipped = parse_csv(text, include_line=True)
    except CatalogError as exc:
        raise OwnerSkuCatalogError(str(exc)) from exc
    if len(records) + skipped > CSV_MAX_ROWS:
        raise OwnerSkuCatalogError(f"SKU CSV 最多允许 {CSV_MAX_ROWS} 行数据。")

    prepared, seen = [], set()
    for raw in records:
        index = raw["_csv_line"]
        sku = clean_sku(raw.get("sku"))
        if len(sku) > 120 or any(ord(char) < 32 for char in sku):
            raise OwnerSkuCatalogError(f"CSV 第 {index} 行 SKU 不能为空、不能超过 120 个字符，也不能包含控制符。")
        normalized = sku.casefold()
        if normalized in seen:
            raise OwnerSkuCatalogError(f"CSV 第 {index} 行 SKU 与前面行重复。")
        seen.add(normalized)
        fields = {}
        for field in TEXT_FIELDS:
            value = normalize_text(raw.get(field))
            if value and len(value) > _TEXT_LIMITS[field]:
                raise OwnerSkuCatalogError(f"CSV 第 {index} 行字段 {field} 不能超过 {_TEXT_LIMITS[field]} 个字符。")
            fields[field] = value
        fields["sku"] = sku
        try:
            fields["active"] = truthy_active(raw.get("active"))
        except CatalogError as exc:
            raise OwnerSkuCatalogError(f"CSV 第 {index} 行：{exc}") from exc
        costs = _normalize_cost_patch(raw, line_number=index)
        prepared.append({"fields": fields, "costs": costs, "line": index})
    return prepared, skipped


def import_owner_skus(owner, content, request_key, *, mode="combined"):
    """Validate the whole CSV first, then atomically upsert only this owner's SKUs."""
    request_key = _request_key(request_key)
    payload_digest = sha256(content if mode == "combined" else mode.encode() + b":" + content).hexdigest()
    prepared, skipped = _prepare_csv(content)
    added = updated = cost_entries = 0
    try:
        with transaction.atomic():
            prior = OwnerSkuImport.objects.select_for_update().filter(owner=owner, request_key=request_key).first()
            if prior is not None:
                if prior.payload_digest != payload_digest:
                    raise OwnerSkuCatalogError("同一导入表单不能替换为另一份 CSV；请刷新页面重新导入。")
                return {"added": prior.added, "updated": prior.updated, "skipped": prior.skipped,
                        "cost_entries": prior.cost_entries, "replayed": True}
            receipt = OwnerSkuImport.objects.create(
                owner=owner, request_key=request_key, payload_digest=payload_digest, skipped=skipped,
            )
            for index, row in enumerate(prepared, start=2):
                fields, costs = row["fields"], row["costs"]
                sku = OwnerSku.objects.select_for_update().filter(owner=owner, sku__iexact=fields["sku"]).first()
                if mode == "ledger_costs":
                    if sku is None:
                        raise OwnerSkuCatalogError(f"CSV 第 {row['line']} 行 SKU 不在当前清单，请先导入商品清单。")
                    if not _cost_supplied(costs):
                        raise OwnerSkuCatalogError(f"CSV 第 {row['line']} 行没有可登记的成本或售价字段。")
                elif sku is None:
                    sku = OwnerSku.objects.create(owner=owner, sku=fields["sku"],
                        name=fields["name"] or "", series=fields["series"] or "",
                        sub_category=fields["sub_category"] or "", size=fields["size"] or "",
                        material=fields["material"] or "", active=True if fields["active"] is None else fields["active"],
                        source="csv_import")
                    added += 1
                else:
                    changed = False
                    for field in TEXT_FIELDS:
                        value = fields[field]
                        if value is not None and getattr(sku, field) != value:
                            setattr(sku, field, value)
                            changed = True
                    if fields["active"] is not None and sku.active != fields["active"]:
                        sku.active = fields["active"]
                        changed = True
                    if changed:
                        sku.source = "csv_import"
                        sku.save()
                        updated += 1
                if mode != "ledger_catalog" and _cost_supplied(costs):
                    row_digest = _digest({"sku": sku.sku, "costs": costs})
                    _snapshot(sku, costs, request_key=f"{request_key}:{index}", source="csv_import",
                              payload_digest=row_digest)
                    cost_entries += 1
            receipt.added, receipt.updated, receipt.cost_entries = added, updated, cost_entries
            receipt.save(update_fields=("added", "updated", "cost_entries"))
    except IntegrityError as exc:
        raise OwnerSkuCatalogError("SKU 或导入请求已被并发写入，请刷新页面后核对结果。") from exc
    return {"added": added, "updated": updated, "skipped": skipped,
            "cost_entries": cost_entries, "replayed": False}


def _variant_code(main, data):
    """Optional deterministic code for new variants. Existing IDs remain verbatim."""
    width, color, process = (normalize("NFKC", str(data.get(k) or "")).strip().upper()
                             for k in ("variant_mm", "variant_color", "variant_process"))
    if not any((width, color, process)):
        return main
    if data.get("owner_sku_id"):
        raise OwnerSkuCatalogError("自动子码只在登记新商品时使用。")
    base = normalize("NFKC", main).strip().upper()
    if not re.fullmatch(r"[0-9A-Z一-鿿][0-9A-Z一-鿿._-]*", base):
        raise OwnerSkuCatalogError("自动子码的主款号请用字母、汉字、数字、点、短横线或下划线，并以字母、汉字或数字开头。")
    if not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,3})?", width) or Decimal(width) <= 0:
        raise OwnerSkuCatalogError("使用子码时请按毫米填写带宽，须大于 0，最多 5 位整数、3 位小数。")
    if not re.fullmatch(r"[0-9A-Z一-鿿_]{1,24}", color) or (process and not re.fullmatch(r"[0-9A-Z一-鿿_]{1,24}", process)):
        raise OwnerSkuCatalogError("请填写色号，工艺代号可选。每项限 24 个字母、汉字、数字或下划线。")
    mm = format(Decimal(width).normalize(), "f")
    return f"{base}-W{mm}-C{color}" + (f"-P{process}" if process else "")


def save_owner_sku(owner, data):
    """Create or edit one owner SKU and optionally append a cost fact snapshot."""
    key = _request_key(data.get("request_key"))
    sku_code = _variant_code(clean_sku(data.get("sku")), data)
    if not sku_code or len(sku_code) > 120 or any(ord(char) < 32 for char in sku_code):
        raise OwnerSkuCatalogError("SKU 不能为空、不能超过 120 个字符，也不能包含控制符。")
    sku_id = str(data.get("owner_sku_id") or "").strip()
    fields = {"sku": sku_code}
    for field in TEXT_FIELDS:
        value = normalize_text(data.get(field)) or ""
        if len(value) > _TEXT_LIMITS[field]:
            raise OwnerSkuCatalogError(f"{field} 不能超过 {_TEXT_LIMITS[field]} 个字符。")
        fields[field] = value
    active_value = str(data.get("active", "")).strip()
    if active_value not in {"yes", "no"}:
        raise OwnerSkuCatalogError("请选择 SKU 是否在售。")
    fields["active"] = active_value == "yes"
    costs = _normalize_cost_patch(data)
    digest = _digest({"owner_sku_id": sku_id, "fields": fields, "costs": costs})

    try:
        with transaction.atomic():
            prior = OwnerSkuMutation.objects.select_for_update().filter(owner=owner, request_key=key).first()
            if prior is not None:
                if prior.payload_digest != digest:
                    raise OwnerSkuCatalogError("同一保存表单不能修改内容；请刷新页面后重试。")
                return {"sku": prior.sku, "replayed": True}

            if sku_id:
                try:
                    sku = OwnerSku.objects.select_for_update().get(owner=owner, pk=sku_id)
                except OwnerSku.DoesNotExist as exc:
                    raise OwnerSkuCatalogError("找不到你名下的 SKU。") from exc
                conflict = OwnerSku.objects.filter(owner=owner, sku__iexact=sku_code).exclude(pk=sku.pk).exists()
            else:
                sku = None
                conflict = OwnerSku.objects.filter(owner=owner, sku__iexact=sku_code).exists()
            if conflict:
                raise OwnerSkuCatalogError("你名下已经有同编码 SKU。")

            if sku is None:
                sku = OwnerSku(owner=owner, source="manual")
            for field, value in fields.items():
                setattr(sku, field, value)
            sku.source = "manual"
            sku.save()

            if _cost_supplied(costs):
                cost_digest = _digest({"fields": fields, "costs": costs})
                _snapshot(sku, costs, request_key=key, source="manual", payload_digest=cost_digest)
            OwnerSkuMutation.objects.create(owner=owner, sku=sku, request_key=key, payload_digest=digest)
    except IntegrityError as exc:
        raise OwnerSkuCatalogError("SKU 已被并发写入，请刷新页面后核对结果。") from exc
    return {"sku": sku, "replayed": False}


def check_owner_sku_return_filters(post):
    """Reject invalid ledger return state before committing a form submission."""
    params = QueryDict("", mutable=True)
    for key in ("owner_sku_q", "owner_sku_active", "owner_sku_page"):
        for value in post.getlist(key):
            params.appendlist(key, value)
    try:
        owner_sku_filters(params)
    except ValueError as exc:
        raise OwnerSkuCatalogError(str(exc)) from exc


def owner_sku_filters(params):
    """Validate the split catalog's independent search, active and page parameters."""
    allowed = {"owner_sku_q", "owner_sku_active", "owner_sku_page"}
    if any(key not in allowed or len(values) != 1 for key, values in params.lists()):
        raise ValueError("SKU 清单查询参数无效。")
    query = params.get("owner_sku_q", "").strip()
    active = params.get("owner_sku_active", "all")
    page = params.get("owner_sku_page", "1")
    if (len(query) > 120 or any(ord(char) < 32 for char in query)
            or active not in {"all", "active", "inactive"}
            or not _OWNER_SKU_PAGE.fullmatch(page)):
        raise ValueError("请输入 120 字以内的 SKU 查询词，选择有效在售状态和正整数页码。")
    return {"q": query, "active": active}, page


def _filtered_skus(owner, query, active):
    skus = OwnerSku.objects.filter(owner=owner)
    if query:
        skus = skus.filter(Q(sku__icontains=query) | Q(name__icontains=query)
                           | Q(series__icontains=query) | Q(sub_category__icontains=query))
    if active == "active":
        skus = skus.filter(active=True)
    elif active == "inactive":
        skus = skus.filter(active=False)
    return skus.order_by("sku", "id")


def _cost_history(skus, limit):
    ids = [sku.pk for sku in skus]
    entries = list(OwnerSkuCostEntry.objects.filter(sku_id__in=ids).annotate(
        position=Window(expression=RowNumber(), partition_by=[F("sku_id")],
                         order_by=[F("created_at").desc(), F("id").desc()]),
    ).filter(position__lte=limit).order_by("sku_id", "-created_at", "-id"))
    by_sku = {}
    for entry in entries:
        bucket = by_sku.setdefault(entry.sku_id, [])
        if len(bucket) < limit:
            bucket.append(entry)
    return by_sku


def owner_sku_export_batches(owner, *, query, active):
    """Scan the filtered catalog once, without repeated page counts or offsets."""
    size = OWNER_SKU_PAGE_SIZE
    items = _filtered_skus(owner, query, active).iterator(chunk_size=size)
    while skus := list(islice(items, size)):
        latest = _cost_history(skus, 1)
        yield [(sku, next(iter(latest.get(sku.pk, ())), None)) for sku in skus]


def owner_sku_rows(owner, *, query="", active="all", page="1"):
    """Read one owner's filtered SKU page and its latest five cost evidence rows."""
    page_obj = Paginator(_filtered_skus(owner, query, active), OWNER_SKU_PAGE_SIZE).get_page(page)
    skus = list(page_obj.object_list)
    by_sku = _cost_history(skus, 5)
    rows = [{"sku": sku, "request_key": new_request_key(), "cost_history": by_sku.get(sku.pk, [])}
            for sku in skus]
    return rows, page_obj
