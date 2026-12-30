"""Counted remnants are a subset of stock, never an extra receipt."""
from collections import defaultdict
from decimal import Decimal

from django.core.exceptions import ValidationError


def counted_lots(events):
    latest = {}
    for event in events:
        entry = event.details
        latest[entry["material"], entry["tag"].casefold()] = event
    balances = defaultdict(Decimal)
    for event in latest.values():
        entry = event.details
        balances[entry["material"]] += Decimal(entry["remaining"])
    return latest, balances


def _lot_quantity(d):
    amount = f'{d["remaining"]} {d["unit"]}'
    if d["unit"] not in ("米", "码"):
        return amount
    rolls = "每卷余长未登记"
    if d.get("roll_count") and d.get("single_length"):
        rolls = f'{d["roll_count"]} 卷，每卷 {d["single_length"]} {d["unit"]}'
    return f"总量 {amount} · {rolls}"


def available_lots(owner, destination):
    from .models import TradeStep
    records = (TradeStep.objects.filter(order__owner=owner, kind="remnant").exclude(order=destination)
               .order_by("pk").values_list("pk", "order_id", "order__number", "details"))
    latest = {}
    for pk, order_id, number, d in records.iterator():
        latest[order_id, d["material"], d["tag"].casefold()] = pk, number, d
    return [(str(pk), f'{number} · {d["material"]} {d["name"]} · {d["tag"]} · {d["bin_name"]} · {_lot_quantity(d)}')
            for pk, number, d in latest.values() if Decimal(d["remaining"]) > 0]


def transfer_lot(user, destination, revision, data):
    from django.core.exceptions import PermissionDenied
    from django.db import transaction
    from django.utils import timezone
    from .models import TradeOrder, TradeStep
    from .policy import can_view_business_workflows
    from .trade_logic import require, state

    with transaction.atomic():
        origin_id = (TradeStep.objects.filter(pk=data["source_lot"], order__owner=user, kind="remnant")
                     .exclude(order=destination).values_list("order_id", flat=True).first())
        # Both transfers and ordinary order updates must see one consistent balance.
        locked = {r.pk: r for r in TradeOrder.objects.select_for_update().filter(
            owner=user, pk__in=[origin_id, destination.pk]).order_by("pk")}
        if not can_view_business_workflows(user) or len(locked) != 2:
            raise PermissionDenied
        origin, current = locked[origin_id], locked[destination.pk]
        require(str(current.revision) == revision, "本单已更新，请刷新后再核对。")
        source, target = state(origin), state(current)
        record = next((r for r in source["remnants"].values() if str(r.pk) == data["source_lot"]), None)
        require(record, "余料已经重新盘点或转出，请刷新后核实余量。")
        require(target["approved"] and target["shipment"] not in ("已出运", "已交提单副本"),
                "请确认接收单的生产指令已核对且尚未出运。")
        lot, amount = record.details, data["amount"]
        mat = target["materials"][data["material"]]
        require(mat.details["unit"] == lot["unit"], "单位不同，不能直接转料。")
        require(mat.details["name"].casefold() == lot["name"].casefold(), "物料名称、规格或颜色不一致，请重新核对。")
        require(amount <= mat.shortage, "转入数量超过本单当前缺口。")
        remaining = Decimal(lot["remaining"]) - amount
        require(remaining >= 0, "转出数量超过本批余量。")
        day = timezone.localdate().isoformat()
        out = dict(lot, day=day, remaining=str(remaining), sent=str(amount), destination=str(current.pk),
                   evidence=data["evidence"], result=f'{lot["tag"]} · 转到 {current.number} {amount} {lot["unit"]}，剩 {remaining}')
        if lot.get("single_length"):
            length = Decimal(lot["single_length"])
            require(remaining % length == 0, "请按整卷转出，拆卷后先按实际长度重新盘点。")
            out["roll_count"] = int(remaining / length)
        sent = TradeStep.objects.create(order=origin, actor=user, kind="remnant", details=out)
        received = dict(material=data["material"], movement="余料转入", day=day, amount=str(amount), bad="0",
                        location=data["location"], note=data["evidence"], origin=str(origin.pk), source_step=sent.pk,
                        result=f'来自 {origin.number} · {lot["material"]} · {lot["tag"]} · {amount} {lot["unit"]}')
        TradeStep.objects.create(order=current, actor=user, kind="stock", details=received)
        for order in (origin, current):
            order.revision += 1
            order.save(update_fields=["revision", "updated"])


def count_lot(data, snapshot):
    code = data["material"]
    mat = snapshot["materials"][code]
    item = mat.details["item"]
    operations = [p for p in snapshot["plans"].values() if p.details["item"] == item]
    if not operations or any(p.left for p in operations):
        raise ValidationError("请先完成本款全部工序，仍在生产的用料不能计入余料。")
    existing = snapshot["remnants"].get((code, data["tag"].casefold()))
    stages = {str(row.pk) for row in operations}
    if any(r.details["plan"] in stages and r.details["day"] > data["day"].isoformat()
           for r in snapshot["groups"]["report"]):
        raise ValidationError("盘点日期不能早于本款最后一份生产日报。")
    prior = Decimal(existing.details["remaining"]) if existing else Decimal(0)
    if existing and data["day"].isoformat() < existing.details["day"]:
        raise ValidationError("盘点日期不能早于本批上次登记。")
    if not prior and not data["remaining"]:
        raise ValidationError("新批次请填实际剩余数量。填 0 只用于撤回已有余料登记。")
    if data["remaining"] > mat.available - mat.reserved + prior:
        raise ValidationError(f'余料超过本物料尚未登记的在库量，本批最多可登记 {mat.available-mat.reserved+prior} {mat.details["unit"]}。')
    if data["roll_count"] or data["single_length"]:
        if not data["roll_count"] or not data["single_length"] or mat.details["unit"] not in ("米", "码"):
            raise ValidationError("只对米或码填写残卷，请同时填写卷数和相同的每卷余长。")
        if data["roll_count"] * data["single_length"] != data["remaining"]:
            raise ValidationError("残卷数乘每卷余长与实点数量不符。长度不同请分批填写。")
    data.update(unit=mat.details["unit"], item=item, name=mat.details["name"],
                result=f'{data["tag"]} · {prior} → {data["remaining"]} {mat.details["unit"]}')
