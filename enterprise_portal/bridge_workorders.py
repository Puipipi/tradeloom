"""Validate an existing ERP Work Order for a single order-local factory binding.

The caller scopes the read, reserves the remote identity and checks the posted
Manufacture link on refresh. This module never creates a transaction or a job.
"""

from collections import defaultdict
from decimal import Decimal

from . import bridge_factory as factory
from . import bridge_master


class _Mismatch(ValueError):
    """Only fixed, user-facing messages may cross the projection boundary."""


def _require(ok, message):
    if not ok:
        raise _Mismatch(message)


def _identifier(value):
    return (isinstance(value, str) and value and value == value.strip() and value not in (".", "..")
            and len(value) <= 255 and value.isprintable())


def _current(order, snapshot, name, kind, key):
    history = snapshot.get("groups", {}).get(kind)
    latest = {r.details[key]: r for r in history or ()}
    # A cleared selection must never fall back to a superseded design or material.
    rows = snapshot.get(name, latest)
    if history is not None:
        _require(rows.keys() == latest.keys() and all(
            r.pk == latest[k].pk and r.details == latest[k].details for k, r in rows.items()
        ), "款式或用料版本已变化，请刷新本单。")
    _require(all(getattr(r, "order_id", order.pk) == order.pk and getattr(r, "kind", kind) == kind
                 and r.details[key] == k for k, r in rows.items()), "请核对本单款式和物料归属。")
    return rows


def _read_order(actual):
    _require(isinstance(actual, dict) and actual.get("doctype") == "Work Order"
             and _identifier(actual.get("name")) and type(actual.get("docstatus")) is int
             and actual["docstatus"] == 1, "仅能关联已提交且未撤销的 ERP 工单。")
    data = bridge_master.project("Work Order", actual)
    _require(data and _identifier(data.get("bom_no")) and data["required_items"],
             "请回读完整工单，核对物料清单、工序及原料明细。")
    for table in ("operations", "required_items"):
        names = set()
        for row in actual[table]:
            _require(row.get("parent", actual["name"]) == actual["name"]
                     and row.get("parenttype", "Work Order") == "Work Order"
                     and row.get("parentfield", table) == table and row.get("docstatus", 1) == 1,
                     "工单明细与原单不符，请重新回读。")
            if "name" in row:
                _require(_identifier(row["name"]) and row["name"] not in names, "请核对重复或无效的工单明细。")
                names.add(row["name"])
            if table == "required_items":
                _require(all(Decimal(str(row.get(k, 0))) == 0 for k in ("transferred_qty", "returned_qty")),
                         "工单已有转料或退料记录，请核对在制仓。")
    return dict(name=data["name"], docstatus=1, data=data)


def _completed_usage(order, snapshot, source, materials, target):
    # Completed can only be refreshed against the actual approved report history.
    stages = [op for op in factory.job_progress(order, snapshot) if op["item"] == source]
    _require(stages, "已完工工单缺少本单报工依据，请核对。")
    reports = [r for op in stages for r in op["reports"]]
    factory._operations(stages, target)
    factory._release(order, snapshot, source, reports, target)
    final_day = [r["day"] for r in stages[-1]["reports"] if r["good"]][-1]
    _require(all(r["day"] <= final_day for r in reports), "请核对末道完工日期和各工序日报日期。")
    stock = snapshot["groups"].get("stock", ())
    used, _, _ = factory._consumption(stages, reports, materials, stock)
    return used


def _inputs(cfg, materials, used, product):
    # Exactly the planner's master/lot resolution and one row per ERP stock item.
    units, quantities = {}, defaultdict(Decimal)
    for code, details in materials.items():
        sku = factory._material_code(cfg["materials"], code, details)
        unit = factory._mapped(cfg["uoms"], details["unit"], "库存单位")
        _require(product != sku and units.setdefault(sku, unit) == unit,
                 "请区分成品和原料，核对每种原料的库存单位。")
        if used is not None:
            quantities[sku] += used[code]
    _require(units, "本款缺少原料依据，请先核对物料清单。")
    if used is None:
        return [dict(item_code=sku, uom=unit) for sku, unit in units.items()]
    return [dict(item_code=sku, uom=units[sku], qty=qty) for sku, qty in quantities.items() if qty]


def project(order, snapshot, cfg, source, actual) -> dict:
    """Return a detached wo:<design.pk> link or raise ValueError for manual review.

    Pass the existing queue parameters as cfg["order"] before adding a new
    binding. A completed read requires a pre-existing mapping. It cannot prove
    the associated Stock Entry was submitted, which the caller must check.
    """
    try:
        link = _read_order(actual)
        name, data = link["name"], link["data"]
        _require(order.pk and _identifier(source), "请先选择本单有效款式。")
        groups = snapshot.get("groups", {})
        _require(all(getattr(r, "order_id", order.pk) == order.pk and getattr(r, "kind", kind) == kind
                     for kind in ("design", "material", "plan", "stock", "report", "quality", "floor_check", "floor_review")
                     for r in groups.get(kind, ())), "请核对本单工序、用料及抽检记录归属。")
        designs = _current(order, snapshot, "items", "design", "item")
        design = designs.get(source)
        _require(design and type(design.pk) is int and design.pk > 0, "请先选择本单当前款式。")
        bindings = cfg.get("order", {}).get("work_orders", {})
        _require(isinstance(bindings, dict) and bindings.get(source, name) == name
                 and all(k == source or v != name for k, v in bindings.items()),
                 "工单与已选款式不符或已被其他款式使用，请核对原关联。")
        target = factory._qty(design.details["qty"])
        _require(target > 0 and target == target.to_integral_value() and target == Decimal(data["qty"]),
                 "工单数量须与本款整件数量一致。")
        output = dict(item_code=cfg["items"][source], uom=cfg["product_uoms"][source],
                      t_warehouse=cfg["finished_warehouse"], qty=target)
        _require(all(_identifier(v) for v in (cfg["company"], cfg["wip_warehouse"], output["item_code"],
                                             output["uom"], output["t_warehouse"]))
                 and cfg["wip_warehouse"] != output["t_warehouse"], "请核对公司、成品、单件单位和仓库映射。")
        rows = _current(order, snapshot, "materials", "material", "material")
        materials = {code: row.details for code, row in rows.items() if row.details["item"] == source}
        completed = data.get("status") == "Completed"
        _require(not completed or bindings.get(source) == name, "已完工工单只能核对原关联，请勿重复入库。")
        used = _completed_usage(order, snapshot, source, materials, target) if completed else None
        inputs = _inputs(cfg, materials, used, output["item_code"])
        # Reuse all factory checks on private comparison rows. No cfg or queue mutation.
        candidate = dict(cfg, order={"work_orders": {**bindings, source: name}})
        expected = dict(company=cfg["company"], items=[*inputs, output])
        try:
            factory._work_order(candidate, {f"wo:{design.pk}": link}, design, expected, completed)
        except factory._Review as problem:
            # The Work Order guard uses fixed Chinese messages only.
            raise _Mismatch(str(problem)) from None
        return link
    except _Mismatch:
        raise
    except (KeyError, TypeError, AttributeError, ValueError, ArithmeticError):
        raise ValueError("请核对本单款式、用料归属、实际报工和 ERP 工单完整回读。") from None
