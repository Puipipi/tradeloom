"""A self-contained, stateless exercise with fixed inputs and no model instances."""
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from types import SimpleNamespace
from urllib.parse import urlencode

from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils import timezone

from .trade_logic import dec, quote_unit, release_ready, show, state, validate
from .trade_packing import carton_marks


OPTIONS = (
    ("qty", "模拟客户需求", (("135","135 件"),("120","120 件"),("240","240 件"))),
    ("vendor", "供应商含运费报价", (("2","甲厂 · 每米 2 元"),("3","乙厂 · 每米 3 元"))),
    ("margin", "目标毛利率", (("20","20%"),("25","25%"))),
    ("cargo", "质检和出运", (("pending","抽检待复核"),("shipped","已出运，未交提单副本"),
                           ("copy","复检通过，已交提单副本"))),
    ("paid", "买家付款", (("30","已收三成定金"),("0","未到账"),("100","已收全款"))),
)


class _Example:
    """The only step source is this request's private list. No models or session state."""
    currency = "CNY"
    carton_limit = None

    def __init__(self):
        self.day = timezone.localdate()
        self.due = self.day + timedelta(days=10)
        self._rows = []
        self.steps = SimpleNamespace(all=self._rows.copy)
        self.snapshot = state(self)

    def add(self, kind, **fields):
        details = validate(self, fields, kind, self.snapshot)
        row = SimpleNamespace(pk=len(self._rows) + 1, kind=kind, details=details)
        self._rows.append(row)
        self.snapshot = state(self)
        return row


STAGES = (
    ("quote", "询价与报价"), ("deposit", "签约与定金"), ("stock", "备料与领料"),
    ("inspect", "报工与抽检"), ("pack", "返工复检与装箱"), ("ship", "订舱到出运"),
    ("copy", "交提单副本"), ("paid", "尾款核对"), ("release", "负责人复核放单"),
)


def calculation(values, stage=None):
    qty, price, margin = int(values["qty"]), dec(values["vendor"]), dec(values["margin"])
    order = _Example()
    vendor = "甲厂" if price == 2 else "乙厂"
    design = order.add("design", item="DEMO", name="样例礼品带", qty=qty, per_box=30)
    offer = order.add("offer", item="DEMO", vendor=vendor, tax="含税含运", unit="米",
                      price=price, need=qty*2, moq=100, extra=0)
    labor = order.add("labor", item="DEMO", process="打卷", seconds=dec(36), pieces=1,
                      wage=dec(20), factor=dec(100), actual=None)
    cost = order.add("cost", item="DEMO", source="供应商实报", offer=str(offer.pk), usage=dec(2),
                     loss=dec(0), exchange=dec(1), margin=margin, tube=dec("0.3"), disc=0, bag=0,
                     other=0, rent=0, freight=0, customs=0, carton=dec(3), old=None)
    unit = quote_unit(dec(cost.details["unit_cost"]), margin)
    amount = (unit * qty).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    result = dict(qty=qty, price=price, vendor=vendor, margin=margin, labor=labor.details["result"],
                  cost=show(dec(cost.details["cost_cny"])), unit=unit, amount=amount)
    material = dict(item="DEMO", material="样例带材", unit="米", usage=dec(2), vendor=vendor,
                    unit_price=price, spare=dec(3), spare_pricing="free", arrival=order.day)
    pack = dict(first=1, net=9, gross=10, tail_net=5, tail_gross=6, length=40, width=30, height=20)
    if stage is None:
        # Independent what-if choices in the original calculator never advance the guided example.
        paid = (amount * dec(values["paid"]) / 100).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        cargo = values["cargo"]
        shipment = {"pending":"未订舱", "shipped":"已出运", "copy":"已交提单副本"}[cargo]
        return dict(result, paid=paid, balance=amount-paid, cargo=cargo,
                    material=order.add("material", **material).details["result"],
                    boxes=carton_marks(design.details, pack),
                    eligible=release_ready(cargo != "pending", shipment, amount-paid, False))

    if stage == "quote":
        return result
    deposit = (amount * Decimal("0.30")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    order.add("contract", amount=amount, deposit=deposit, deposit_date=order.day, balance_date=order.due)
    order.add("payment", day=order.day, direction="客户到账", ref="DEMO-1", amount=deposit)
    result.update(paid=order.snapshot["paid"], balance=order.snapshot["balance"])
    if stage == "deposit":
        return result

    supply = order.add("material", purchase="DEMO-PO", **material)
    order.add("review", decision="核对通过")
    order.add("stock", material="样例带材", movement="到货验收", amount=supply.required, bad=0, day=order.day)
    order.add("stock", material="样例带材", movement="生产领料", amount=qty*2, bad=0, day=order.day)
    if stage == "stock":
        return dict(result, material=supply.details["result"], issued=show(supply.issued), free=show(supply.free))

    plan = order.add("plan", item="DEMO", process="打卷", sequence=1, start=order.day,
                     station="模拟工位", operator="模拟班组", machines=1, workers=1, rate=800)
    order.add("report", plan=str(plan.pk), operator="模拟班组", day=order.day, good=qty, bad=0,
              hours=dec(qty)/100, used=qty*2, waste=0)
    initial = order.add("quality", item="DEMO", day=order.day, checked=10, defects=1, decision="待返工")
    if stage == "inspect":
        return dict(result, done=plan.done, inspection=initial.details["result"], ready=order.snapshot["ready"])

    passed = order.add("quality", item="DEMO", day=order.day, checked=10, defects=0, decision="复检通过")
    packed = order.add("pack", item="DEMO", volume=None, **pack)
    if stage == "pack":
        return dict(result, inspection=passed.details["result"], boxes=packed.details["mark_rows"],
                    packing=packed.details["result"], ready=order.snapshot["ready"])

    for i, status in enumerate(("已订舱", "已报关", "已出运", "已交提单副本"), 1):
        order.add("ship", stage=status, day=order.day, ref=f"DEMO-S{i}")
        if stage == "ship" and status == "已出运":
            break
    if stage in ("paid", "release"):
        order.add("payment", day=order.day, direction="客户到账", ref="DEMO-2", amount=order.snapshot["balance"])
    if stage == "release":
        order.add("release", day=order.day)
    s = order.snapshot
    return dict(result, shipment=s["shipment"], copy=s["copy_record"], eligible=s["can_release"],
                paid=s["paid"], balance=s["balance"], released=s["released"])


def practice(params):
    stage = params.get("walk")
    names = dict(STAGES)
    fields = OPTIONS if stage is None else OPTIONS[:3]
    allowed = {"report", "walk", *(key for key, _, _ in fields)}
    if (params.get("report") != "practice" or set(params) - allowed
            or any(len(params.getlist(k)) != 1 for k in params)
            or (stage is not None and stage not in names)):
        raise PermissionDenied
    values = {}
    options = []
    for key, label, pairs in fields:
        selected = params.get(key, pairs[0][0])
        if selected not in dict(pairs):
            raise PermissionDenied
        values[key] = selected
        options.append((key, label, pairs, selected))

    # Only fixed commercial choices travel with the link. Always replay earlier events.
    terms = {key: values[key] for key, _, _ in OPTIONS[:3]}
    base = "?" + urlencode({"report": "practice", **terms})
    links = [(label, base + "&walk=" + code) for code, label in STAGES]
    context = dict(options=options, start=links[0][1], calculator=base, stage=stage, **calculation(values, stage))
    if stage:
        index = list(names).index(stage)
        context.update(title=names[stage], position=index+1, length=len(links),
                       previous=links[index-1] if index else None,
                       following=links[index+1] if index+1 < len(links) else None)
    return HttpResponse(render_to_string("enterprise_portal/trade_practice.html", context),
                        headers={"Referrer-Policy":"no-referrer", "X-Robots-Tag":"noindex, noarchive"})
