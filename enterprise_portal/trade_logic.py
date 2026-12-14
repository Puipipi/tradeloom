"""Order arithmetic and checkpoints. No provider calls or external actions."""
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_CEILING
from math import ceil

from django.core.exceptions import ValidationError
from django.utils import timezone



def require(condition, message):
    if not condition:
        raise ValidationError(message)


def dec(value):
    return Decimal(str(value or 0))


def show(value):
    return format(value, ".6f").rstrip("0").rstrip(".") or "0"


def recent(rows, key):
    return {row.details[key]: row for row in rows}


def percent(a, b):
    return f"{100 * dec(a) / dec(b):.1f}%" if b else "待补数量"


def state(order):
    rows = list(order.steps.all())
    groups = defaultdict(list)
    for row in rows:
        groups[row.kind].append(row)
    def last(kind):
        return groups[kind][-1].details if groups[kind] else {}
    items = recent(groups['design'], 'item')
    materials = recent(groups['material'], 'material')
    plans = {str(row.pk): row for row in groups['plan']}
    packs = recent(groups['pack'], 'item')
    quality = recent(groups['quality'], 'item')
    contract = last("contract")
    paid = outflow = dec(0)
    for row in groups['payment']:
        d = row.details
        if d['direction'] == '实际支出':
            outflow += dec(d['amount'])
        else:
            paid += dec(d['amount']) * (1 if d['direction'] == '客户到账' else -1)
    balance = dec(contract.get('amount')) - paid
    today = timezone.localdate()
    alerts = []
    lead = last("lead")
    if lead.get("next_date") and lead["next_date"] <= today.isoformat() and lead["stage"] not in ("暂停", "拒绝联系"):
        alerts.append("跟进到期 · " + lead["action"])
    if contract:
        if contract.get("deposit_date") and contract["deposit_date"] <= today.isoformat() and paid < dec(contract["deposit"]):
            alerts.append("定金未收齐")
        if balance > 0 and contract["balance_date"] <= today.isoformat():
            alerts.append("尾款到期")
    review = groups["review"][-1] if groups["review"] else None
    approved = bool(review and review.details['decision'] == '核对通过'
                    and all(x.pk < review.pk for x in [*items.values(), *materials.values()]))
    inventory = defaultdict(lambda: [dec(0), dec(0)])
    for step in groups["stock"]:
        d = step.details
        stock = inventory[d["material"]]
        if d["movement"] == "到货验收":
            stock[0] += dec(d["amount"]) - dec(d["bad"])
        else:
            stock[1] += dec(d["amount"]) * (1 if d["movement"] == "生产领料" else -1)
    full = bool(materials)
    for code, row in materials.items():
        d = row.details
        row.received, row.issued = inventory[code]
        row.available = row.received - row.issued
        row.required = dec(items[d["item"]].details["qty"]) * dec(d["usage"]) * (1 + dec(d["spare"]) / 100)
        row.shortage = max(dec(0), row.required - row.received)
        if row.shortage:
            full = False
            if d["arrival"] <= today.isoformat():
                alerts.append(f'{code} 到货不足，缺 {show(row.shortage)} {d["unit"]}')
    if items and not approved:
        alerts.append("生产指令待核对")
    done = defaultdict(int)
    daily, weekly = defaultdict(lambda: [0, 0, dec(0), dec(0), dec(0)]), defaultdict(lambda: [0, 0, dec(0), dec(0), dec(0)])
    for row in groups["report"]:
        d = row.details
        done[d["plan"]] += int(d["good"])
        task = plans[d["plan"]].details
        day = date.fromisoformat(d["day"])
        monday = day - timedelta(days=day.weekday())
        for report, start in ((daily, day), (weekly, monday)):
            totals = report[(start, d['operator'], task["process"])]
            for i,k in enumerate(("good","bad","hours","used","waste")):
                totals[i] += dec(d[k])
    def summarize(data):
        return [(*key, show(good), show(bad), show(hours), show(good/hours), percent(good, good+bad), percent(waste, used))
                for key,(good,bad,hours,used,waste) in sorted(data.items(), reverse=True)]
    by_item = defaultdict(list)
    booking = defaultdict(list)
    for key,row in plans.items():
        d = row.details
        by_item[d["item"]].append(row)
        row.done = done[key]
        row.left = int(items[d["item"]].details["qty"]) - row.done
        row.days = ceil(dec(row.left) / (dec(d["machines"]) * dec(d["rate"])))
    for item, stages in by_item.items():
        deadline = order.due
        for row in sorted(stages,key=lambda x:int(x.details['sequence']),reverse=True):
            row.latest = deadline - timedelta(days=max(0,row.days-1))
            if row.days:
                deadline = row.latest - timedelta(days=1)
        start = today
        for row in sorted(stages,key=lambda x:int(x.details['sequence'])):
            d = row.details
            if not row.days:
                continue
            start = max(start, date.fromisoformat(d["start"]),
                        max((date.fromisoformat(m.details['arrival']) for m in materials.values()
                             if m.details["item"] == item and m.shortage), default=today))
            row.begin = start
            row.finish = start + timedelta(days=row.days-1)
            if row.finish > order.due:
                alerts.append(f'{item} · {d["process"]} 预计 {row.finish}，影响整单交期')
            for station in (d["station"], d["operator"]):
                for left, right, prior in booking[station]:
                    if left <= row.finish and right >= start and prior != row.pk:
                        alerts.append(f'{station} 同期有多道工序，请核对人手和设备')
                booking[station].append((start, row.finish, row.pk))
            start = row.finish + timedelta(days=1)
    packing = []
    for code,item in items.items():
        stages = by_item[code]
        reasons = []
        if not any(m.details['item'] == code for m in materials.values()):
            reasons.append("缺物料清单")
        if any(m.shortage for m in materials.values() if m.details["item"] == code):
            reasons.append("到货不足")
        if not stages or any(r.left for r in stages):
            reasons.append("工序未完成")
        if code not in quality or quality[code].details["decision"] == "待返工":
            reasons.append("待检或待返工")
        if code not in packs:
            reasons.append("未装箱")
        item.pending = "、".join(reasons)
        if item.pending:
            packing.append(f"{code} · {item.pending}")
    if len(items)>1 and packing:
        alerts.append("多款同出，" + "，".join(packing[:5]))
    ready = bool(items and contract and approved and full and not packing)
    shipment = last("ship").get("stage","未订舱")
    released = bool(groups["release"])
    can_release = ready and shipment == "已交提单副本" and balance == 0 and not released
    if released and balance != 0:
        alerts.append("放单后账款有变化，请复核")
    if today >= order.due and shipment not in ("已出运","已交提单副本"):
        alerts.append("交货日期已到，请核对出运状态")
    if released:
        phase="已登记放单"
    elif shipment=="已交提单副本":
        phase="待放单" if can_release else "待核收款"
    elif shipment in ("已报关","已出运") or ready:
        phase=shipment if shipment!="未订舱" else "可安排出运"
    elif not items:
        phase="待录款式"
    elif not contract:
        phase="询价与洽谈"
    elif not approved:
        phase="待核对指令"
    elif not full:
        phase="待齐料"
    elif not plans:
        phase="待排产"
    elif any(p.left for p in plans.values()) or any(not by_item[k] for k in items):
        phase="生产中"
    else:
        phase="抽检与装箱"
    notices = list(dict.fromkeys(alerts))
    return dict(phase=phase, rows=rows, items=items, materials=materials, plans=plans, packs=packs, approved=approved,
                contract=contract, lead=lead, paid=paid, outflow=outflow, net=paid-outflow,
                balance=balance, alerts=notices, daily=summarize(daily), weekly=summarize(weekly),
                ready=ready, shipment=shipment, released=released, can_release=can_release, groups=groups)


def validate(order, data, kind, s):
    g, items, materials, plans = s["groups"], s["items"], s["materials"], s["plans"]
    item = data.get("item")
    qty = int(items[item].details["qty"]) if item in items else 0
    if kind not in {"lead","payment","assign","release"}:
        require(s["shipment"] not in ("已出运", "已交提单副本") or kind == "ship", "已出运，不能再改动这批货的生产记录。")
    if kind == "lead":
        if data["stage"] in ("暂停","拒绝联系"):
            data["next_date"] = None
        else:
            require(data["next_date"] and data["action"], "请选择下次跟进日期和下一步行动。")
        if any(data[k] is not None for k in ("retail","low","high")):
            require(data["retail"] and data["low"] is not None and data["high"] is not None
                    and data["low"] <= data["high"] and data["source_price"], "反推需填写零售价、合理的上下限和来源。")
            data["result"] = "采购价假设区间 " + " 至 ".join(show(data["retail"]*data[k]/100) for k in ("low","high")) + " " + order.currency
    elif kind == "design":
        require(not g["stock"] and not g["plan"] and not g["pack"], "已经排产、收货或装箱，变更请另开修订单。")
        require(len(items)<500 or item in items, "本单最多 500 个款号。")
        if item in items:
            require(data["request"] and data["spec"], "修改款式需要保留客户原话及工厂做法。")
        data["result"] = f'共 {ceil(data["qty"]/data["per_box"])} 箱，未满箱件数 {data["qty"]%data["per_box"]}'
    elif kind == "offer":
        if data["need"] < data["moq"] and data["extra"] is None:
            data["result"] = "低于起订量，待供应商确认补价"
        else:
            data["result"] = "本批参考价 " + show(data["need"]*data["price"] + dec(data["extra"])) + " 元"
    elif kind == "labor":
        rate = 3600 * data["pieces"] / data["seconds"] * data["factor"]/100
        unit = data["wage"]/rate
        data.update(unit_cost=str(unit), result=f"每小时 {show(rate)} 件，每件 {show(unit)} 元")
        if data["actual"] is not None:
            data["result"] += f'，实际每件差 {show(data["actual"]-unit)} 元'
    elif kind == "cost":
        offer = next(row.details for row in g["offer"] if str(row.pk)==data["offer"])
        require(offer["item"]==item, "报价和款号不符。")
        require(offer["tax"]!="待确认", "请先确认税费及运费口径。")
        require(order.currency!="CNY" or data["exchange"]==1, "人民币结算时汇率应为 1。")
        labor = recent([row for row in g["labor"] if row.details["item"]==item],"process")
        require(labor, "请先录入这款的工时测算。")
        use = (qty*data["usage"]*(1+data["loss"]/100)).quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
        require(use==dec(offer["need"]), f"计入损耗后需要 {show(use)}，与询价量不符，请按实际用量重新询价。")
        require(use>=dec(offer["moq"]) or offer["extra"] is not None,"低于起订量，请先取得补价确认。")
        pieces = sum(dec(row.details["unit_cost"]) for row in labor.values())
        packing = sum(data[k] for k in ("tube","disc","bag","other"))
        overhead = sum(data[k] for k in ("rent","freight","customs"))+dec(offer["extra"])
        cost = ((use*dec(offer["price"])+overhead+ceil(qty/int(items[item].details["per_box"]))*data["carton"])/qty + pieces + packing)
        fx = cost / data["exchange"]
        rounded_cost = fx.quantize(Decimal("0.00000001"),rounding=ROUND_CEILING)
        quote = (rounded_cost/(1-data["margin"]/100)).quantize(Decimal("0.0001"), rounding=ROUND_CEILING)
        data.update(qty=qty, unit_cost=format(rounded_cost,"f"),
                    result=f"每件成本 {show(cost)} 元，建议单价 {quote} {order.currency}")
        data["breakdown"] = {
            "材料": show(use * dec(offer["price"]) / qty),
            "人工": show(pieces + data["other"]),
            "包装": show(packing - data["other"] + ceil(qty / int(items[item].details["per_box"])) * data["carton"] / qty),
            "补价、分摊与运输": show(overhead / qty),
        }
        if data["old"] is not None:
            data["result"] += f'，比上次每件差 {show(quote-data["old"])}'
    elif kind == "contract":
        require(not s["contract"],"本单已有合同，不能重复登记。")
        require(data["deposit"]<=data["amount"] and (not data["deposit"] or data["deposit_date"] and data["deposit_date"]<=data["balance_date"]), "核对定金、定金到期日和尾款到期日。")
    elif kind == "material":
        require(not g["stock"] and not g["plan"],"已收料或排产，不能替换物料清单。")
        key = data["material"]
        require(key not in materials or materials[key].details['item']==item, "跨款物料请使用不同批号。")
        need = qty * data["usage"] * (1+data["spare"]/100)
        data.update(result=f'需 {show(need)} {data["unit"]}，含备品参考总价 {show(need*data["unit_price"])} 元')
    elif kind == "review":
        require(items and all(any(m.details["item"]==code for m in materials.values()) for code in items), "请给每一款补齐物料后再核对。")
        require(not g["stock"] and not g["plan"],"已经安排生产或收货，核对结论已锁定。")
    elif kind == "stock":
        require(s["approved"], "请先核对通过生产指令。")
        mat = materials[data["material"]]
        if data["movement"]=="到货验收":
            require(data["bad"]<=data["amount"],"不合格数量不能大于到货数。")
        else:
            require(not data["bad"],"仅到货验收填写不合格数。")
            limit = mat.available if data["movement"]=="生产领料" else mat.issued
            require(data["amount"]<=limit, f"超过可用数量 {show(limit)}。")
    elif kind == "plan":
        require(s["approved"], "请先完成指令核对。")
        require(len(plans)<160, "本单工序过多，请分单。")
        require(not g['report'], "已有日报，工序顺序已锁定。")
        require(not any(r.details["item"]==item and int(r.details["sequence"])==data["sequence"] for r in plans.values()),"同一款的工序顺序不能重复。")
        require(not any(r.details["item"]==item and r.details["process"]==data["process"] and r.details["station"]==data["station"] for r in plans.values()),"这项工序已经安排在该工位，请先核对已排的工作。")
        require(data["machines"]*data["rate"]*3650>=qty and 2000<=data["start"].year<=2100, "排期跨度过大，请检查产能和日期。")
    elif kind == "report":
        plan=plans[data["plan"]]
        code=plan.details["item"]
        require(data["good"]+data["bad"]>0 and data["waste"]<=data["used"], "请核对产量和材料损耗。")
        require(data["good"]<=plan.left, "超过该工序剩余数量。")
        require(all(m.issued>0 for m in materials.values() if m.details["item"]==code), "本款还有物料未领用。")
        require(all(r.done>=plan.done+data['good'] for r in plans.values() if r.details["item"]==code
                    and int(r.details["sequence"])<int(plan.details["sequence"])), "超过前一道工序已完成数量。")
    elif kind == "quality":
        require(any(r.details["item"]==item for r in plans.values()) and not any(r.left for r in plans.values() if r.details["item"]==item),"请先完成该款工序。")
        require(data["defects"]<=data["checked"]<=qty and (not data["defects"] or data["decision"]=="待返工"), "请核对抽检数量，有不合格件时先登记待返工。")
    elif kind == "pack":
        tail = qty % int(items[item].details["per_box"])
        boxes = ceil(qty/int(items[item].details["per_box"]))
        require(data["gross"]>=data["net"],"毛重不能小于净重。")
        require(not tail or (data["tail_gross"] and data["tail_net"] and data["tail_gross"]>=data["tail_net"]),"非整箱需要核实尾箱净重和毛重。")
        end = data["first"]+boxes-1
        for key,r in s["packs"].items():
            require(key==item or end<int(r.details["first"]) or data["first"]>int(r.details["end"]),"箱号已被其他款使用。")
        volume = data["length"]*data["width"]*data["height"]/1000000
        data.update(end=end, boxes=boxes, cbm=volume*boxes)
        for k in ("net","gross"):
            data["sum_"+k] = data[k]*(boxes-int(bool(tail))) + (data["tail_"+k] if tail else 0)
        data["result"] = (f'箱号 {data["first"]}–{end}，{boxes} 箱，{show(volume*boxes)} m³，'
                          f'净重 {show(data["sum_net"])} kg，毛重 {show(data["sum_gross"])} kg')
        if data["volume"]:
            data["result"]+=f'，按体积估算每柜最多 {int(data["volume"]/volume)} 箱'
    elif kind == "ship":
        steps=["未订舱","已订舱","已报关","已出运","已交提单副本"]
        require(steps.index(data["stage"])==steps.index(s["shipment"])+1,"按订舱、报关、出运、交提单副本的顺序记录。")
        require(data["stage"] not in steps[2:] or s["ready"],"请先完成合同、各款备料、生产、质检和装箱。")
        require(not g["ship"] or data["day"].isoformat()>=g["ship"][-1].details["day"],"进度日期不能早于上一步。")
    elif kind == "payment":
        require(s["contract"], "请先登记合同。")
        require(not any(r.details["ref"].casefold()==data["ref"].casefold() for r in g["payment"]), "该流水号已登记。")
        if data["direction"]=="客户退款":
            require(data["amount"]<=s["paid"], "退款超过累计实收。")
    elif kind == "release":
        require(s["can_release"],"出运资料、抽检或收款尚未核清，或已登记放单。")
    if 'day' in data:
        require(data["day"]<=timezone.localdate(),"实际发生日期不能晚于今天。")
    return {k:str(v) if isinstance(v,(Decimal,date)) else v for k,v in data.items()}

def schedule_collisions(order, snapshot):
    from .models import TradeOrder
    others = (TradeOrder.objects.filter(owner=order.owner,steps__kind="plan")
              .exclude(pk=order.pk).exclude(steps__kind="release").distinct().prefetch_related("steps"))
    alerts = set()
    for other in others.iterator(chunk_size=25):
        for stage in state(other)["plans"].values():
            if not stage.left:
                continue
            for current in snapshot["plans"].values():
                if current.left and stage.begin<=current.finish and stage.finish>=current.begin:
                    for key in ("station","operator"):
                        if stage.details[key].casefold()==current.details[key].casefold():
                            alerts.add(f'{current.details[key]} 与 {other.number} 排期重叠，请核实可用产能')
    return sorted(alerts)
