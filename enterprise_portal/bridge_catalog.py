"""Owner-reviewed, additive ERP master bindings. Remote reads never hold database locks."""
import json
from copy import deepcopy
from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction

from . import bridge_connection as connection, bridge_mapping, bridge_remote as remote
from . import bridge_service as service, trade_domains
from .bridge_remote import Problem
from .policy import can_view_business_workflows
from .bridge_snapshot import state

_SALES = {"customers", "income_account", "receivable_account", "price_list"}
_PRODUCTION = {"suppliers", "materials", "uoms", "warehouse", "wip_warehouse",
               "rejected_warehouse", "expense_account", "payable_account", "buying_price_list"}
# Items, finished goods storage, cost centre and payment settings can serve both workflows.
_ACCOUNTS = {"receivable_account": ["Receivable"], "payable_account": ["Payable"],
             "bank_account": ["Bank", "Cash"]}
_FIELDS = {
    "Customer": "customer_name disabled is_frozen",
    "Supplier": "supplier_name disabled is_frozen",
    "Item": "item_code item_name disabled is_stock_item has_variants stock_uom is_sales_item is_purchase_item",
    "UOM": "enabled",
    "Warehouse": "company disabled is_group",
    "Cost Center": "company disabled is_group",
    "Account": "company disabled is_group account_currency freeze_account account_type root_type",
    "Price List": "enabled currency buying selling",
    "Mode of Payment": "enabled",
}
_TITLES = {"Customer": "customer_name", "Supplier": "supplier_name", "Item": "item_name"}
_SALT = "enterprise.bridge.catalog.v1"
_CHANGED = "订单、业务范围或基础资料已变化，请重新查找并逐项核对。"
_LIMIT = 30


def _require(ok, message=_CHANGED):
    if not ok:
        raise Problem(message)


@dataclass
class _Scope:
    conn: object
    order: object
    rows: dict
    materials: list
    sales: bool
    stamp: str


def _locked(owner, oid, revision, version):
    _require(getattr(owner, "is_authenticated", False), "请由企业负责人登录后操作。")
    # The phase switch also locks this row, even before the first TradeEnablement exists.
    actor = get_user_model().objects.select_for_update().filter(pk=owner.pk).first()
    _require(actor and can_view_business_workflows(actor), "仅企业业务负责人可绑定基础资料。")
    domains = trade_domains.for_owner(actor.pk)
    _require(domains.sales or domains.production, "请先启用对应业务。")
    try:
        conn, queue, order = service.lock_queue(actor, oid, revision, version)
    except ValidationError:
        raise Problem("请重新选择本企业的订单。") from None
    _require(isinstance(conn.mappings, dict) and all(
        isinstance(conn.mappings.get(k, {}), dict) for k in bridge_mapping.LOCAL
    ), "原映射格式异常，请先核对已有资料。")
    rows = {}
    for row in bridge_mapping.mapping_rows(conn, order):
        key = row["key"]
        if row["value"] or (key in _SALES and not domains.sales) or (
                key in _PRODUCTION and not domains.production):
            continue
        rows[f"pick_{len(rows)}"] = (key, row["source"])
    materials = []
    if domains.production:
        for code, line in state(order)["materials"].items():
            d = line.details
            aliases = sorted({v for v in (code, d.get("erp_master")) if v})
            materials.append((aliases, d.get("unit")))
    stamp = service.digest([actor.pk, str(order.pk), order.revision, order.number, order.currency,
                            order.customer if domains.sales else "", order.due.isoformat(),
                            conn.origin, conn.instance, conn.company, conn.currency, conn.revision,
                            queue.version, domains.mode, domains.revision, conn.mappings, rows, materials])
    return _Scope(conn, order, rows, materials, domains.sales, stamp)


def _eligible(scope, key, doc):
    kind = remote.MASTER[key]
    if (not isinstance(doc.get("modified"), str) or not doc["modified"]
            or any(not isinstance(doc.get(k), (str, int, type(None))) for k in _FIELDS[kind].split())):
        return False
    if any(doc.get(k) not in (None, 0, "0", "", "No") for k in
           ("disabled", "is_group", "is_frozen", "freeze_account")):
        return False
    if kind in ("Account", "Warehouse", "Cost Center") and doc.get("company") != scope.conn.company:
        return False
    if kind in ("Price List", "Mode of Payment", "UOM") and doc.get("enabled") not in (1, "1"):
        return False
    if kind == "Account":
        if doc.get("account_currency") != scope.conn.currency:
            return False
        if key in _ACCOUNTS:
            return doc.get("account_type") in _ACCOUNTS[key]
        return doc.get("root_type") == key.split("_")[0].title()
    if kind == "Price List":
        side = "selling" if key == "price_list" else "buying"
        return doc.get("currency") == scope.conn.currency and doc.get(side) in (1, "1")
    if kind == "Item":
        role = "is_purchase_item" if key == "materials" else "is_sales_item"
        return (doc.get("is_stock_item") in (1, "1") and isinstance(doc.get("stock_uom"), str)
                and bool(doc["stock_uom"])
                and (key == "items" and not scope.sales or doc.get(role) in (1, "1"))
                and doc.get("has_variants") in (0, "0") and doc.get("item_code") == doc["name"])
    if kind == "Warehouse":
        return not any(scope.conn.mappings.get(k) == doc["name"] for k in remote.MASTER
                       if k.endswith("warehouse"))
    return True


def _filters(scope, key):
    kind = remote.MASTER[key]
    filters = []
    if kind in ("Account", "Warehouse", "Cost Center"):
        filters.extend([["company", "=", scope.conn.company], ["is_group", "=", 0], ["disabled", "=", 0]])
    if kind == "Account":
        filters.append(["account_currency", "=", scope.conn.currency])
        filters.append(["account_type", "in", _ACCOUNTS[key]] if key in _ACCOUNTS
                       else ["root_type", "=", key.split("_")[0].title()])
    if kind == "Price List":
        filters.extend([["currency", "=", scope.conn.currency],
                        ["selling" if key == "price_list" else "buying", "=", 1]])
    if kind in ("UOM", "Price List", "Mode of Payment"):
        filters.append(["enabled", "=", 1])
    return filters


def _projection(kind, doc):
    return service.digest([doc.get(f) for f in ["name", "modified", *_FIELDS[kind].split()]])


def _lookup(client, scope, key, terms):
    """Frappe v16 list API. Exact codes or display names only for local identities."""
    kind = remote.MASTER[key]
    fields = ["name", "modified", *_FIELDS[kind].split()]
    params = {"fields": json.dumps(fields), "filters": json.dumps(_filters(scope, key)),
              "order_by": "name asc", "limit_page_length": str(_LIMIT + 1)}
    title = _TITLES.get(kind)
    if terms:
        columns = ["name", title] if title else ["name"]
        params["or_filters"] = json.dumps([[col, "in", terms] for col in columns])
    response = client._request_json("GET", remote.resource(client, kind), params=params)
    docs = response.get("data") if isinstance(response, dict) else None
    _require(isinstance(docs, list), "ERPNext 基础资料列表无法核对。")
    found = {}
    for doc in docs[:_LIMIT]:
        _require(isinstance(doc, dict), "ERPNext 基础资料格式异常。")
        name = remote.valid_name(doc.get("name"))
        if terms and name not in terms and doc.get(title) not in terms:
            continue
        if not _eligible(scope, key, doc):
            continue
        _require(name not in found, "ERPNext 返回了重复编号，请先核对原资料。")
        found[name] = doc
    return found, len(docs) > _LIMIT


def _read(client, scope, key, name):
    doc = remote.master(client, key, name, scope.conn.company, scope.conn.currency)
    _require(_eligible(scope, key, doc), "所选资料已停用、用途不符或属于其他公司，请重新核对。")
    return doc


def _aliases(scope, source):
    return {code for codes, unit in scope.materials if source in codes for code in codes}


def _candidates(client, scope):
    cache, items, result = {}, {}, []
    maps = scope.conn.mappings

    def units(key, codes):
        choices = set()
        for code in codes:
            sku = maps.get(key, {}).get(code)
            if sku and (key, sku) not in items:
                items[key, sku] = _read(client, scope, key, sku)["stock_uom"]
            if sku:
                choices.add(items[key, sku])
            else:
                choices.update(suggested.get((key, code), ()))
        return choices

    suggested = {}
    # Item rows must precede the units derived from them, even if the main form changes its order.
    ordered = sorted(scope.rows.items(), key=lambda pair: pair[1][0] in ("product_uoms", "uoms"))
    for field, (key, source) in ordered:
        kind = remote.MASTER[key]
        known = set()
        terms = {source} if source else set()
        if key == "materials":
            terms.update(_aliases(scope, source))
            known = {maps.get(key, {}).get(code) for code in terms} - {None, ""}
            if known:
                terms = known
        elif key == "product_uoms":
            terms = units("items", [source])
        elif key == "uoms":
            terms = units("materials", [code for codes, unit in scope.materials
                                        if unit == source for code in codes])
        terms = sorted(t for t in terms if t)
        # Do not query every UOM when an order's inventory item is unknown.
        cache_key = (kind if kind == "Warehouse" else key, tuple(terms))
        if cache_key not in cache:
            cache[cache_key] = (({}, False) if source and not terms else _lookup(client, scope, key, terms))
        docs, truncated = cache[cache_key]
        if kind == "Item":
            if key == "materials" and known:
                docs = {n: d for n, d in docs.items() if n in known and len(known) == 1}
            existing = {maps.get("product_uoms", {}).get(source)} if key == "items" else {
                maps.get("uoms", {}).get(unit) for codes, unit in scope.materials if source in codes}
            existing -= {None, ""}
            if existing:
                docs = {n: d for n, d in docs.items() if existing == {d["stock_uom"]}}
            suggested[key, source] = {d["stock_uom"] for d in docs.values()}
        options = []
        for name, doc in docs.items():
            display = doc.get(_TITLES.get(kind))
            text = name + (f" · {display}" if display and display != name else "")
            if kind == "Item":
                text += " · 库存单位 " + doc["stock_uom"]
            value = signing.dumps([scope.stamp, field, name, _projection(kind, doc)], salt=_SALT)
            options.append({"text": text, "name": name, "value": value})
        result.append(dict(field=field, key=key, label=bridge_mapping.LABELS[key], source=source,
                           options=options, truncated=truncated))
    return result


def _client(scope):
    client = connection.client_for(scope.conn)
    connection.validate_company(client, scope.conn.company, scope.conn.currency)
    return client


def preview(owner, oid, revision, version):
    with transaction.atomic(durable=True):
        scope = _locked(owner, oid, revision, version)
    rows = _candidates(_client(scope), scope) if scope.rows else []
    with transaction.atomic(durable=True):
        _require(_locked(owner, oid, revision, version).stamp == scope.stamp)
    return dict(rows=rows, available=sum(bool(row["options"]) for row in rows),
                company=scope.conn.company, currency=scope.conn.currency)


def _selections(scope, data):
    _require(data.get("action") == "catalog" and data.get("confirm") == "yes",
             "请明确确认所选基础资料。")
    allowed = {"action", "csrfmiddlewaretoken", "version", "revision", "confirm"}
    selected = []
    for field in data:
        _require(field in scope.rows or field in allowed, "出现未核对的选择，请重新预览。")
        _require(not hasattr(data, "getlist") or len(data.getlist(field)) == 1, "请勿重复提交同一项。")
        if field in allowed or not data[field]:
            continue
        try:
            stamp, slot, name, digest = signing.loads(data[field], salt=_SALT, max_age=900)
        except (signing.BadSignature, ValueError, TypeError):
            raise Problem("候选已过期或不属于本次预览，请重新查找。") from None
        _require(stamp == scope.stamp and slot == field)
        selected.append((*scope.rows[field], name, digest))
    _require(selected, "请至少选择一条需要绑定的资料。")
    return selected

def _review(client, scope, selected):
    mappings = deepcopy(scope.conn.mappings)
    changes, stock, checked_units = [], {}, set()
    for key, source, target, expected in selected:
        doc = _read(client, scope, key, target)
        _require(_projection(remote.MASTER[key], doc) == expected)
        if key in ("items", "materials"):
            stock[key, target] = doc["stock_uom"]
        if key in ("uoms", "product_uoms"):
            checked_units.add(target)
        dest = mappings.setdefault(key, {}) if source else mappings
        field = source or key
        _require(field not in dest, "已有映射不能覆盖，请重新核对。")
        dest[field] = target
        changes.append(dict(key=key, source=source, target=target, modified=doc["modified"]))

    warehouses = [mappings[k] for k in remote.MASTER if k.endswith("warehouse") and mappings.get(k)]
    _require(len(warehouses) == len(set(warehouses)), "原料、在制、成品及不合格品仓须分开。")

    def check_unit(key, sku, unit):
        _require(sku, "请同时选择对应的库存物料，再核对单位。")
        if (key, sku) not in stock:
            stock[key, sku] = _read(client, scope, key, sku)["stock_uom"]
        if unit not in checked_units:
            _read(client, scope, "uoms", unit)
            checked_units.add(unit)
        _require(stock[key, sku] == unit, "所选物料和单位不一致，请核对一对一库存单位。")

    edited = {(key, source) for key, source, *_ in selected}
    for key, source in edited:
        if key in ("items", "product_uoms"):
            unit = mappings.get("product_uoms", {}).get(source)
            if unit:
                check_unit("items", mappings.get("items", {}).get(source), unit)
    for codes, unit in scope.materials:
        if ("uoms", unit) not in edited and not any(("materials", c) in edited for c in codes):
            continue
        skus = {mappings["materials"][c] for c in codes if c in mappings.get("materials", {})}
        _require(len(skus) <= 1, "主料号和本地采购批号指向不同物料，请核对原映射。")
        target = mappings.get("uoms", {}).get(unit)
        if target:
            check_unit("materials", next(iter(skus), None), target)
    return mappings, changes


def apply(owner, oid, revision, version, data):
    """Only selected, signed rows may be added. Invalidate every affected queue exactly once."""
    with transaction.atomic(durable=True):
        scope = _locked(owner, oid, revision, version)
        _require(str(data.get("revision", revision)) == str(revision)
                 and str(data.get("version", version)) == str(version))
        selected = _selections(scope, data)
    mappings, changes = _review(_client(scope), scope, selected)
    with transaction.atomic(durable=True):
        current = _locked(owner, oid, revision, version)
        _require(current.stamp == scope.stamp)
        current.conn.mappings = mappings
        connection.touch(current.conn)
        connection.audit(current.conn, owner, "批量核对基础资料", order=current.order,
                         changes=changes, revision=current.conn.revision)
    return len(changes)
