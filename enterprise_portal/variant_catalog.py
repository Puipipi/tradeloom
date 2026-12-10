"""Owner-scoped product variants used by the private workbook material gate."""

from decimal import Decimal, InvalidOperation
import re

from django.db import IntegrityError, transaction

from workbench.materials.store import ITEM_CODE
from workbench.models import ProductVariant, VariantComponent

_DECIMAL = re.compile(r"(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,8})?\Z")
MAX_COMPONENTS = 50


class VariantCatalogError(ValueError):
    pass


def parse_components(text):
    if not isinstance(text, str) or len(text) > 3000:
        raise VariantCatalogError("组件格式无效。")
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split()
        if len(parts) not in {2, 3}:
            raise VariantCatalogError("每行填写物料编码、数量，可选 main 或 optional。")
        code, quantity = parts[:2]
        role = parts[2] if len(parts) == 3 else "main"
        if not ITEM_CODE.fullmatch(code) or not _DECIMAL.fullmatch(quantity) or role not in {"main", "optional"}:
            raise VariantCatalogError("组件编码、正数数量或角色格式无效。")
        try:
            if not Decimal(quantity).is_finite() or Decimal(quantity) <= 0:
                raise VariantCatalogError("组件数量必须大于 0。")
        except InvalidOperation:
            raise VariantCatalogError("组件数量格式无效。") from None
        rows.append({"item_ref": code, "quantity": quantity, "role": role})
    if len(rows) > MAX_COMPONENTS:
        raise VariantCatalogError(f"组件最多 {MAX_COMPONENTS} 行。")
    return rows


@transaction.atomic
def save_variant(*, owner, variant_code, name, components):
    if not isinstance(variant_code, str) or not ITEM_CODE.fullmatch(variant_code.strip()):
        raise VariantCatalogError("机型编码格式无效。")
    variant_code = variant_code.strip().upper()
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        raise VariantCatalogError("机型名称必填且长度受限。")
    if not isinstance(components, list) or len(components) > MAX_COMPONENTS:
        raise VariantCatalogError("组件清单格式无效。")
    try:
        variant = ProductVariant.objects.select_for_update().get(owner=owner, variant_code=variant_code)
    except ProductVariant.DoesNotExist:
        try:
            variant = ProductVariant.objects.create(owner=owner, variant_code=variant_code,
                                                    name=name.strip(), source="workbook")
        except IntegrityError:
            raise VariantCatalogError("机型编码已存在，请重新读取。") from None
    else:
        variant.name = name.strip()
        variant.save(update_fields=["name", "updated_at"])
    VariantComponent.objects.filter(variant=variant).delete()
    VariantComponent.objects.bulk_create([
        VariantComponent(variant=variant, position=index, **component)
        for index, component in enumerate(components, 1)
    ])
    return variant


def load_variants(owner_id):
    return tuple(ProductVariant.objects.filter(owner_id=owner_id).prefetch_related("components"))


def resolve_variant(reference, *, owner_id, variants=None):
    if not isinstance(reference, str):
        return None
    key = " ".join(reference.split()).upper()
    if not key:
        return None
    catalog = tuple(variants) if variants is not None else load_variants(owner_id)
    for variant in catalog:
        if " ".join(variant.variant_code.split()).upper() == key:
            return variant
    return None


__all__ = ["VariantCatalogError", "load_variants", "parse_components", "resolve_variant", "save_variant"]
