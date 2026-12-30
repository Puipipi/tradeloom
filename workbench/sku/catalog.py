"""Pure CSV and value parsing for the owner-scoped SKU catalog.

The header aliases and blank-versus-zero rules follow the isolated PR #27
catalog and cost-input helpers. This module deliberately does not write data;
the enterprise owner service validates the complete payload before a transaction.
"""
from __future__ import annotations

import csv
import io
import re
from decimal import Decimal, InvalidOperation

LEDGER_ESCAPES = "织贸文本转义_v1"

CATALOG_COLS = [
    ("sku", "SKU"),
    ("name", "商品名称"),
    ("series", "系列"),
    ("sub_category", "子系列"),
    ("size", "规格"),
    ("material", "材质"),
    ("active", "在售"),
]

CATALOG_ALIAS = {
    "型号": "sku", "货号": "sku", "编码": "sku", "商品编码": "sku",
    "名称": "name", "品名": "name", "商品名": "name",
    "大类": "series", "产品系列": "series", "子类": "sub_category", "类目": "sub_category",
    "尺寸": "size", "宽度": "size", "材料": "material", "面料": "material",
    "状态": "active", "是否在售": "active",
}

COST_ALIASES = {
    "price": "price", "售价": "price", "售价USD": "price", "售价EUR": "price",
    "售价JPY": "price", "售价GBP": "price", "售价AUD": "price", "售价HKD": "price",
    "售价CNY": "price", "price_currency": "price_currency", "币种": "price_currency",
    "cost_cny": "cost_cny", "采购价CNY": "cost_cny", "采购成本CNY": "cost_cny",
    "freight_cny": "freight_cny", "头程CNY": "freight_cny", "头程运费CNY": "freight_cny",
    "units": "units", "预估月销": "units", "commission": "commission", "佣金%": "commission",
    "hs_code": "hs_code", "HS编码": "hs_code", "HS代码": "hs_code",
    "export_rebate_basis_cny": "export_rebate_basis_cny", "退税基数CNY": "export_rebate_basis_cny",
    "export_rebate_rate": "export_rebate_rate", "退税估算率": "export_rebate_rate",
    "出口退税估算率": "export_rebate_rate", "退税率": "export_rebate_rate",
}

TEXT_FIELDS = ("name", "series", "sub_category", "size", "material")
COST_DECIMAL_FIELDS = ("price", "cost_cny", "freight_cny", "units", "commission")
_INACTIVE_WORDS = ("0", "false", "no", "n", "停用", "下架", "否", "淘汰", "off")
_ACTIVE_WORDS = ("1", "true", "yes", "y", "是", "在售", "active", "on")
_NUMERIC = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$")


class CatalogError(ValueError):
    """The CSV or a provided field cannot be accepted as catalog evidence."""


def label_map() -> dict[str, str]:
    mapping = {key: key for key, _label in CATALOG_COLS}
    mapping.update({label: key for key, label in CATALOG_COLS})
    mapping.update(CATALOG_ALIAS)
    mapping.update(COST_ALIASES)
    return mapping


def clean_sku(value) -> str:
    return str(value or "").strip()


def truthy_active(value) -> bool | None:
    """None means unspecified; a literal 0/否 means inactive."""
    if value is None:
        return None
    text = str(value).strip().lower()
    if not text:
        return None
    if text in _INACTIVE_WORDS:
        return False
    if text in _ACTIVE_WORDS:
        return True
    raise CatalogError("在售列仅接受 是/否、1/0、true/false 或 yes/no。")


def parse_csv(text: str, *, include_line=False) -> tuple[list[dict], int]:
    text = (text or "").lstrip("\ufeff")
    if not text.strip():
        raise CatalogError("CSV 内容为空。")
    records, skipped = [], 0
    mapping = label_map()
    try:
        rows = csv.DictReader(io.StringIO(text, newline=""), strict=True)
        if not rows.fieldnames:
            raise CatalogError("CSV 首行必须包含 SKU 表头。")
        headers = [mapping.get(str(name or "").strip().lstrip("\ufeff")) for name in rows.fieldnames]
        if rows.fieldnames.count(LEDGER_ESCAPES) > 1:
            raise CatalogError("CSV 文本转义列重复。")
        if "sku" not in headers:
            raise CatalogError("CSV 首行必须包含 SKU 列。")
        mapped_headers = [header for header in headers if header is not None]
        if len(mapped_headers) != len(set(mapped_headers)):
            raise CatalogError("CSV 中同一个字段不能出现多个表头。")
        price_header_currency = None
        for column, key in zip(rows.fieldnames, headers):
            header = str(column or "").strip().upper()
            if key == "price" and header.startswith("售价") and header[-3:] in {"USD", "EUR", "CNY", "JPY", "GBP", "AUD", "HKD"}:
                price_header_currency = header[-3:]
                break
        for raw in rows:
            if None in raw:
                raise CatalogError(f"CSV 第 {rows.line_num} 行列数不一致。")
            record = {}
            for column, value in raw.items():
                key = mapping.get(str(column or "").strip().lstrip("\ufeff"))
                if key:
                    record[key] = value
            # Only reverse explicitly marked spreadsheet escapes, never literal apostrophes.
            marker = raw.get(LEDGER_ESCAPES)
            if marker:
                for key in marker.split("|"):
                    value = record.get(key) or ""
                    if (key not in ("sku", *TEXT_FIELDS, "hs_code") or not value.startswith("'")
                            or not value[1:].lstrip().startswith(("=", "+", "-", "@"))):
                        raise CatalogError(f"CSV 第 {rows.line_num} 行文本转义标记与内容不匹配。")
                    record[key] = value[1:]
            if clean_sku(record.get("sku")):
                price = record.get("price")
                explicit_currency = str(record.get("price_currency") or "").strip()
                if price_header_currency and price is not None and str(price).strip():
                    if explicit_currency and re.fullmatch(r"[A-Za-z]{3}", explicit_currency):
                        if explicit_currency.upper() != price_header_currency:
                            raise CatalogError(f"CSV 第 {rows.line_num} 行显式币种与售价列币种表头冲突。")
                    elif not explicit_currency:
                        record["price_currency"] = price_header_currency
                if include_line:
                    # Use the same physical line as currency and column-count diagnostics.
                    record["_csv_line"] = rows.line_num
                records.append(record)
            else:
                skipped += 1
    except csv.Error as exc:
        raise CatalogError("CSV 格式无效，请检查引号和换行。") from exc
    if not records:
        raise CatalogError("没有解析到 SKU 行。")
    return records, skipped


def normalize_text(value) -> str | None:
    return None if value is None or not str(value).strip() else str(value).strip()


def parse_decimal(value, label: str, *, percent=False) -> Decimal | None:
    """Blank remains None; an explicit zero remains Decimal(0)."""
    if value is None or not str(value).strip():
        return None
    text = str(value).strip()
    has_percent_suffix = text.endswith("%")
    numeric = text[:-1].strip() if has_percent_suffix else text
    if not _NUMERIC.fullmatch(numeric):
        raise CatalogError(f"{label} 必须是有效数字。")
    try:
        number = Decimal(numeric)
    except InvalidOperation as exc:
        raise CatalogError(f"{label} 必须是有效数字。") from exc
    if percent:
        # Match PR #27: accept 15, 0.15 and 15%, then persist the ratio.
        if has_percent_suffix or number > 1:
            number /= Decimal(100)
    elif has_percent_suffix:
        raise CatalogError(f"{label} 不接受百分号。")
    if not number.is_finite() or number < 0:
        raise CatalogError(f"{label} 必须是非负有限数值。")
    integer_digits = max(0, len(number.as_tuple().digits) + number.as_tuple().exponent)
    if integer_digits > 12 or max(0, -number.as_tuple().exponent) > 6:
        raise CatalogError(f"{label} 最多允许 6 位小数。")
    return number
