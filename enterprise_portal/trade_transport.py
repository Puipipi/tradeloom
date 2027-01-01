"""Booking deadlines and physical hand-offs recorded by the owner."""
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.utils import timezone


MOMENTS = ("docs_due", "gate_due", "weight_due", "docs_sent", "gate_in", "weighed")
BEFORE_SAILING = ("已订舱", "已报关")


def freight_quote(data):
    if data["sea_currency"] == "CNY" and data["sea_rate"] != 1:
        raise ValidationError("海运按人民币报价时汇率请填 1。")
    if data["sail_date"] > data["eta_date"]:
        raise ValidationError("预计到港日期不能早于开船日期。")
    ocean = (data["sea_cost"] + data["fuel_cost"]) * data["sea_rate"]
    per_box = ocean + sum(data[k] for k in ("truck_cost", "weigh_cost", "loading_cost"))
    fixed = sum(data[k] for k in ("customs_cost", "insurance_cost", "other_cost"))
    total = (data["units"] * per_box + fixed).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    data.update(unit_cny=per_box, fixed_cny=fixed, total_cny=total,
                result=f'{data["forwarder"]} · {data["quote_ref"]} · 整票 {total} 元')


def freight_table(steps, today):
    """Only compare current offers with identical endpoints, scope, equipment and quantity."""
    latest, groups = {}, {}
    for row in steps:
        d = row.details
        latest[d["forwarder"].casefold(), d["quote_ref"].casefold()] = row
    for row in latest.values():
        d = row.details
        key = (d["origin_port"].casefold(), d["destination_port"].casefold(),
               d["scope"], d["box_type"], d["units"])
        group = groups.setdefault(key, dict(basis=d, offers=[]))
        # An unreadable latest total still supersedes its previous version.
        try:
            amount = Decimal(str(d.get("total_cny")))
            if not amount.is_finite() or amount < 0:
                amount = None
        except ArithmeticError:
            amount = None
        group["offers"].append(dict(d=d, pk=row.pk, expired=d["quote_until"] < today.isoformat(),
                                    amount=amount))
    for group in groups.values():
        offers = group["offers"]
        offers.sort(key=lambda r: (r["amount"] is None, r["expired"], r["amount"], r["d"]["eta_date"]))
        for offer in offers:
            if not offer["expired"] and offer["amount"] is not None:
                offer["gap"] = offer["amount"] - offers[0]["amount"]
    return list(groups.values())


def transport_initial(details):
    values = details.copy()
    for key in MOMENTS:
        if values.get(key):
            values[key] = datetime.fromisoformat(values[key])
    return values


def transport_readback(snapshot):
    """Group current facts by local day. Keep all revisions in save order for the history."""
    groups = snapshot["groups"]
    days, history = {}, []

    def add(day, label, at=""):
        if day:
            days.setdefault(day, []).append((at, label))

    for row in groups["ship"]:
        add(row.details.get("day"), row.details["stage"])
    add(snapshot["transit"].get("arrived"), "实际到港")

    actual = {"docs_sent": "实际交单", "gate_in": "实际进仓", "weighed": "实际过磅"}
    for row in groups["transport"]:
        details = row.details.copy()
        for key in MOMENTS:
            value = details.get(key)
            if not value:
                continue
            try:
                # A date alone cannot establish a midnight handoff.
                if len(value) <= 10:
                    raise ValueError
                when = datetime.fromisoformat(value)
                if timezone.is_aware(when):
                    when = timezone.localtime(when)
            except (TypeError, ValueError, OverflowError):
                details[key] = "待核对"
                continue
            precision = "auto" if when.second or when.microsecond else "minutes"
            details[key] = when.isoformat(" ", timespec=precision)
            if row is groups["transport"][-1] and key in actual:
                add(when.date().isoformat(), actual[key], when.time().isoformat(timespec=precision))
        history.append((row.created, details))
    return [(day, sorted(entries, key=lambda entry: entry[0])) for day, entries in sorted(days.items())], history


def current_transit(groups):
    """The newest arrival estimate also applies when the user edits the booking."""
    updates, plans = groups["transit"], groups["transport"]
    if not plans or (updates and updates[-1].pk > plans[-1].pk):
        return updates[-1].details if updates else {}
    data = updates[-1].details.copy() if updates else dict(route="按原计划", insurance="待确认")
    first = data.get("original_eta") or plans[0].details["arrival_port"]
    expected = plans[-1].details["arrival_port"]
    when = data.get("arrived") or expected
    days = (date.fromisoformat(when) - date.fromisoformat(first)).days
    data.update(original_eta=first, expected=expected, delay=days, result=_arrival_label(when, data.get("arrived"), days))
    return data


def _arrival_label(when, arrived, days):
    label = "实际到港" if arrived else "预计到港"
    delta = f"推迟 {days} 天" if days > 0 else f"提前 {-days} 天" if days < 0 else "与初定日期相同"
    return f"{label} {when} · {delta}"


def update_transit(data, snapshot):
    groups = snapshot["groups"]
    if not groups["ship"]:
        raise ValidationError("请先登记订舱，再更新船期和保险。")
    shipped = next((r.details for r in groups["ship"] if r.details["stage"] == "已出运"), None)
    earliest = (shipped or groups["ship"][0].details)["day"]
    if data["expected"].isoformat() < earliest:
        raise ValidationError("预计到港日不能早于已登记的订舱或出运日。")
    if not shipped and groups["transport"] and data["expected"].isoformat() < groups["transport"][-1].details["departure"]:
        raise ValidationError("预计到港日不能早于预计开船日。船期已变更时请先更新交仓与截期。")
    if data["arrived"] and (not shipped or not earliest <= data["arrived"].isoformat() <= timezone.localdate().isoformat()):
        raise ValidationError("实际到港需先登记出运，日期应在出运日和今天之间。")
    if snapshot["transit"].get("arrived") and not data["arrived"]:
        raise ValidationError("已登记到港，更新保险时请保留实际到港日期。")
    if data["insurance"] == "已取得保单":
        if not data["insurer"] or not data["policy_ref"]:
            raise ValidationError("已取得保单请填写保险机构和保单号或凭据位置。")
    elif data["premium"] is not None:
        raise ValidationError("未取得保单请将保费留空，预算可记在货代报价中。")
    first_eta = (groups["transit"][0].details["original_eta"] if groups["transit"] else
                 groups["transport"][0].details["arrival_port"] if groups["transport"] else data["expected"].isoformat())
    actual_or_forecast = data["arrived"] or data["expected"]
    days = (actual_or_forecast - date.fromisoformat(first_eta)).days
    report = _arrival_label(actual_or_forecast, data["arrived"], days)
    data.update(original_eta=first_eta, delay=days, result=report)


def transit_alerts(transit, today):
    if not transit or transit.get("arrived"):
        return []
    warnings = []
    if transit["expected"] < today.isoformat():
        warnings.append("已过预计到港日，请核实货物位置")
    if transit["delay"] > 0 or transit["route"] != "按原计划":
        warnings.append(f'船期变动 · {transit["route"]} · {transit["result"]}')
    return warnings


def validate_transport(data, snapshot):
    if snapshot["shipment"] not in BEFORE_SAILING:
        raise ValidationError("请在订舱后、实际出运前登记或调整交仓信息。")
    booking = snapshot["groups"]["ship"][0].details
    if data["departure"].isoformat() < booking["day"] or data["arrival_port"] < data["departure"]:
        raise ValidationError("请按订舱、预计开船、预计到港的顺序核对日期。")
    for key, label in (("gate_due", "最晚进仓时间"), ("weight_due", "过磅截止时间")):
        if data[key] and timezone.localdate(data[key]) > data["departure"]:
            raise ValidationError(f"{label}不能晚于预计开船日，请核对船期和截期。")
    for key in ("docs_sent", "gate_in", "weighed"):
        when = data[key]
        if when and (when > timezone.now() or timezone.localdate(when).isoformat() < booking["day"]):
            raise ValidationError("实际交单、进仓和过磅时间须在登记的订舱日与现在之间。")
    if data["gate_in"] and not (data["truck"] and data["warehouse"] and data["gate_ticket"]):
        raise ValidationError("已进仓请补齐拖车或承运方、仓库和进仓凭据。")
    if any(data[k] for k in ("weighed", "weight_kg", "weight_ticket")) and not all(
            data[k] for k in ("weighed", "weight_kg", "weight_ticket")):
        raise ValidationError("请一并填写过磅时间、重量及磅单号。")
    data.update(booking=booking["ref"], result=f'{booking["ref"]} · {data["voyage"]} · 预计到港 {data["arrival_port"]}')


def transport_alerts(details, shipment, now):
    if not details or shipment not in BEFORE_SAILING:
        return []
    notes = []
    for due, actual, label in (("docs_due", "docs_sent", "交单"), ("gate_due", "gate_in", "进仓"),
                               ("weight_due", "weighed", "过磅")):
        if not details.get(due) or details.get(actual):
            continue
        deadline = datetime.fromisoformat(details[due])
        if deadline <= now + timedelta(hours=48):
            when = timezone.localtime(deadline).strftime("%m-%d %H:%M")
            status = "已到期" if deadline <= now else "48 小时内到期"
            notes.append(f"{label}{status} · {when}，请核对进度")
    if details["departure"] < timezone.localdate(now).isoformat():
        notes.append("已过预计开船日，尚未登记出运，请核对船期")
    return notes
