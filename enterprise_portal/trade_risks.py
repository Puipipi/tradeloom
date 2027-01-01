"""Combine order risks only when the owner opens the detailed view."""
from collections import Counter, defaultdict
from datetime import date, timedelta
from decimal import Decimal
from django.core.paginator import Paginator
from django.db.models.fields.json import KeyTextTransform

from .models import TradeOrder, TradeStep
from .trade_cash import installments, payable_hold
from .trade_equipment import stopped_stations
from .trade_logic import show, state
from .trade_readiness import MACHINE_CONFLICT, MachineWindows, readiness, receipt_conflicts


LEVELS=("优先核对","留意进度","暂未发现预警")


def assess(order, snapshot, today, *, stoppages=None):
    contract=snapshot["contract"]
    if not contract:
        return None
    events=[]
    def flag(level,when,message,tab,*,event_id=""):
        events.append(dict(level=level,when=when,message=message,tab=tab,event_id=event_id,
                           shipping=tab in ("ship","payment","payable","release")))

    if not snapshot["released"] and snapshot["bank_review"]["note"]:
        flag(0 if snapshot["bank_review"]["hold"] else 1, today, snapshot["bank_review"]["note"], "payment")
    sailed=snapshot["shipment"] in ("已出运","已交提单副本")
    conflicts=receipt_conflicts(snapshot)
    for conflict in conflicts:
        flag(0,today,conflict["note"],"stock")
    if not sailed:
        if order.due<=today+timedelta(days=7):
            flag(int(order.due>today),order.due,"已到交期，未出运" if order.due<=today else "一周内交货",
                 "ship" if snapshot["ready"] else "plan",event_id=f"delivery:{order.pk}")
        queue=readiness(order,snapshot,today,stoppages=stoppages,conflicts=conflicts)
        if not snapshot["items"]:
            flag(1,order.due,"尚未登记款式","design")
        elif queue:
            for eta,delayed,note,tab in queue["blockers"]:
                flag(int(not delayed),eta,note,tab)
            for fault in queue["stoppages"]:
                flag(0,today,f"{fault.station} · {fault.code} 停机中，请核对未完工序","plan")
            if queue["late"]:
                flag(0,order.due,f'排期预计 {queue["finish"]} 完工，晚于交期',"plan")
            if not queue["approved"]:
                flag(1,order.due,"待核对生产指令","review")
            if queue["unplanned"]:
                mixed=queue["mixed_unplanned"]
                note="部分款式已齐套，整单完工时间待核对 · " if mixed else ""
                flag(int(not mixed),order.due,note+"尚未排产 · "+"、".join(queue["unplanned"]),"plan")

    def money(when,amount,label,tab,currency):
        if amount<=0 or not when:
            return
        day=date.fromisoformat(when) if isinstance(when,str) else when
        if day<=today+timedelta(days=7):
            timing="已逾期" if day<today else "今天到期" if day==today else "一周内到期"
            flag(int(day>today),day,f"{label}{timing} · {show(amount)} {currency}",tab)

    adjustments = snapshot.get("adjustments", {})
    issue = snapshot.get("payment_issue")
    if issue or adjustments.get("ar_hold"):
        flag(0, today, issue or "销售红字及实际退款待核对", "payment")
    else:
        for day,amount,name in installments(contract, snapshot["paid"], balance=snapshot.get("balance")):
            money(day,amount,"应收"+name,"payment",order.currency)
    if snapshot["pending_cash"]:
        flag(0, today, "放单后到账或退款待逐笔复核", "payment")
    if snapshot["excess"] and not adjustments.get("ar_hold"):
        message = "到账超过调整后应收，请核对收款和退款" if adjustments.get("ar") else "到账超过合同额，请核对收款"
        flag(0,today,message,"payment")
    held = False
    for pair, bill in snapshot["obligations"].items():
        if payable_hold(snapshot, pair):
            flag(0, today, bill["label"] + " · 退货和应付调整待核对", "payable")
            held = True
            continue
        money(bill["advance_due"],bill["advance_open"],bill["label"]+" · 应付定金","payable","CNY")
        money(bill["due"],bill["balance_open"],bill["label"]+" · 应付尾款","payable","CNY")
    if not held and payable_hold(snapshot):
        flag(0, today, "采购退货和应付调整待核对", "payable")
    if snapshot["can_release"] and not issue and not adjustments.get("ar_hold"):
        flag(1,today,"账面金额相符，请核对银行实收、核销和放单条件","release")
    events.sort(key=lambda e:(e["level"],e["when"]))
    level=events[0]["level"] if events else 2
    return dict(pk=order.pk,number=order.number,customer=order.customer,receipt_conflicts=conflicts,
                phase="验收数量待核对" if conflicts and not sailed else snapshot["phase"],
                due=order.due,level=level,label=LEVELS[level],events=events,
                first=events[0]["when"] if events else order.due)


def board(owner,today,params):
    from django.db.models import Q
    from .bridge_effective import report_orders, report_state
    # Unsigned work can occupy the same unit, but only signed orders belong on this board.
    relevant=TradeStep.objects.filter(Q(kind="contract") | Q(kind="plan", details__machine_snapshot__isnull=False),
                                      order__owner=owner).values("order_id")
    orders=TradeOrder.objects.filter(owner=owner,pk__in=relevant).prefetch_related("steps").order_by("pk")
    counts=[0]*len(LEVELS)
    selected=params.get("level","")
    if selected not in ("0","1","2"):
        selected=""
    rows=[]
    windows=MachineWindows()
    stoppages=None
    for order in report_orders(orders).iterator(chunk_size=40):
        snapshot=report_state(order)
        windows.collect(order,snapshot)
        if not snapshot["contract"]:
            continue
        if stoppages is None and snapshot["plans"]:
            stoppages=stopped_stations(owner)
        row=assess(order,snapshot,today,stoppages=stoppages)
        if row:
            rows.append(row)
    affected=windows.conflicts()
    for row in rows:
        if row["pk"] in affected:
            row["events"].append(dict(level=0,when=today,message=MACHINE_CONFLICT,tab="plan",event_id="",shipping=False))
            row["events"].sort(key=lambda e:(e["level"],e["when"]))
            row.update(level=0,label=LEVELS[0],first=row["events"][0]["when"])
        counts[row["level"]]+=1
    if selected:
        rows=[row for row in rows if str(row["level"])==selected]
    rows.sort(key=lambda r:(r["level"],r["first"],r["due"],r["number"]))
    return dict(total=sum(counts),levels=list(zip(LEVELS,counts)),selected=selected,
                page=Paginator(rows,20).get_page(params.get("page")))


def agenda(owner,today,params):
    from django.urls import reverse
    from django.utils import timezone
    from .customer_breaks import review_label
    from .models import CompanyMilestone, PurchaseReturn
    from .trade_contacts import followups, BOOKS
    ops=reverse("enterprise-trade-operations")
    calendar=reverse("enterprise-deadlines")
    through=today+timedelta(days=7)
    contacts,profiles=followups(owner,through)
    rows=[]
    def add(day,kind,label,url,task_id):
        timing="日期待确认" if day is None else "已逾期" if day<today else "今天" if day==today else "即将到期"
        rows.append(dict(day=day,kind=kind,label=label,url=url,timing=timing,task_id=task_id))

    for pk,kind,name,day in contacts.values_list("pk","kind","label","next_day"):
        add(day,BOOKS[kind][1]+"跟进",name,f"{ops}?directory={kind}&edit={pk}",f"directory:{pk}")
    now = timezone.now()
    for pk,name,shared,day,zone,dates in profiles.values_list(
            "customer_id","details__display_name","customer__display_name","next_day",
            "details__timezone","details__contact_breaks"):
        label = review_label({"timezone": zone, "contact_breaks": dates}, now)
        add(day,label,name or shared,reverse("enterprise-workbench-customer-detail",args=[pk])+"?tab=overview#followups",
            f"customer:{pk}")
    matters=CompanyMilestone.objects.filter(owner=owner,done_on=None,remind_on__lte=today)
    for pk,title,day in matters.order_by("pk").values_list("pk","title","due"):
        add(day,"企业事项",title,f"{calendar}?edit={pk}",f"milestone:{pk}")
    from django.db.models import Q
    agreements=PurchaseReturn.objects.filter(order__owner=owner,receipt__isnull=True).filter(
        Q(due=None)|Q(due__lte=through))
    for pk,vendor,purchase,day in agreements.order_by("pk").values_list("pk","vendor","purchase","due"):
        add(day,"采购回签",vendor+" · "+purchase,f"{calendar}?contract={pk}",f"purchase:{pk}")
    rows.sort(key=lambda r:(r["day"] or today,r["kind"],r["label"]))
    return Paginator(rows,10).get_page(params.get("agenda"))


def workshop(owner,today,process):
    """Compare like operations. A missing report is not zero output or downtime."""
    start=today-timedelta(days=13)
    records=TradeStep.objects.filter(order__owner=owner)
    recent=list(records.filter(kind__in=("report","idle"),details__day__gte=start.isoformat(),
                               details__day__lte=today.isoformat()).values_list(
        "pk","order_id","order__number","kind","details"))
    if not recent:
        return None
    references={int(d["plan"]) for _,_,_,_,d in recent}
    plans={(oid,str(pk)):name for pk,oid,name in records.filter(pk__in=references,kind="plan").values_list(
        "pk","order_id","details__process")}
    idle=[str(pk) for pk,_,_,kind,_ in recent if kind=="idle"]
    withdrawn=set(records.filter(kind="idle_cancel",details__original__in=idle).values_list(
        "order_id",KeyTextTransform("original", "details")))
    groups=defaultdict(list)
    for pk,oid,number,kind,data in recent:
        name=plans.get((oid,str(data["plan"])))
        if name and (oid,str(pk)) not in withdrawn:
            groups[name].append((oid,number,kind,data))
    if not groups:
        return None
    names=sorted(groups)
    if process not in groups:
        process=names[0]
    by_day={start+timedelta(days=i):dict(hours=Decimal(0),good=0,bad=0,lost=0,orders={},reasons=Counter())
            for i in range(14)}
    for oid,number,kind,d in groups[process]:
        row=by_day[date.fromisoformat(d["day"])]
        row["orders"][oid]=number
        if kind=="idle":
            lost=d["minutes"]*d["people"]
            row["lost"]+=lost
            row["reasons"][d["reason"]]+=lost
        else:
            row["hours"]+=Decimal(str(d["hours"]))
            row["good"]+=int(d["good"])
            row["bad"]+=int(d["bad"])
    hours=sum(r["hours"] for r in by_day.values())
    good=sum(r["good"] for r in by_day.values())
    lost=sum(r["lost"] for r in by_day.values())
    days=list(by_day.values())
    for i,(day,row) in enumerate(by_day.items()):
        row.update(day=day,x=10+i*50,reasons=row["reasons"].most_common(),orders=list(row["orders"].items()))
        if row["hours"]:
            row["rate"]=row["good"]/row["hours"]
            row["display"]=show(row["rate"])
    peaks=max((r.get("rate",0) for r in days),default=0)
    max_lost=max(r["lost"] for r in days)
    line=[]
    for i,row in enumerate(days):
        if "rate" in row:
            row["y"]=format(128-116*row["rate"]/(peaks or 1),".2f")
            op="L" if i and "rate" in days[i-1] else "M"
            line.append(f'{op}{row["x"]},{row["y"]}')
        if row["lost"]:
            row["bar"]=format(44*row["lost"]/max_lost,".2f")
    return dict(process=process,names=names,days=days,lost=lost,peak=show(peaks),max_lost=max_lost,
                start=start,mean=show(good/hours) if hours else None,path=" ".join(line))
