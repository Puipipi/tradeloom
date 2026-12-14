"""Owner-only working contacts. Public references are suggestions, not supplier endorsements."""
import uuid
from decimal import Decimal
from django import forms
from django.core.exceptions import PermissionDenied
from django.db import transaction, IntegrityError
from django.db.models import Q
from django.shortcuts import get_object_or_404, render, redirect
from django.utils import timezone

from .models import TradeContact, TradeOrder, TradeStep, OwnerSupplierReply
from .trade_logic import state
from .policy import can_view_business_workflows
from .trade_forms import DUTIES

BOOKS = {
    "suppliers": ("找供应商", "供应商", ("待核实","已询价","已收样","合作中","暂停合作")),
    "buyers": ("找客户", "客户", ("待核实","已联系","洽谈中","已成交","拒绝联系")),
    "staff": ("人员与分工", "员工或班组", ("在岗","休假","已离岗")),
}
# Curated public supplier / channel leads. Never contacted or fetched by the application.
REFERENCES = {
    "suppliers": [
        ("YAMA Ribbon","中国","缎带、礼品包装、印刷定制","https://www.yamaribbon.com/"),
        ("厦门思蜜丝织带饰品有限公司","中国 · 厦门","缎带、雪纱带、蝴蝶结","https://smithribbon.com/"),
        ("Xiamen Meisida Decoration","中国 · 厦门","装饰织带、蝴蝶结","https://www.mystyleribbon.com/"),
    ],
    "buyers": [
        ("シモジマ","日本","包装用品零售与批发，有缎带和礼品包装分类","https://shimojima.jp/shop/c/c0952/?style=P"),
        ("RIBBON DE OKUROU","日本","东京丝带旗下网店，礼品丝带渠道，需核实外采意愿","https://global.tokyoribbon.com/service/ribbon-shop/"),
    ],
}
INACTIVE = ("暂停合作","拒绝联系","已离岗","休假")


class Card(forms.ModelForm):
    class Meta:
        model = TradeContact
        fields = ("label","area","specialty","source","status","next_day","notes")
        labels = {"label":"名称","area":"所在地区","specialty":"产品与规格","source":"联系依据、网址或展位号",
                  "next_day":"下次跟进","notes":"联系记录与下一步"}
        widgets = {"next_day":forms.DateInput(format="%Y-%m-%d",attrs={"type":"date"}),
                   "notes":forms.Textarea(attrs={"rows":2})}

    def __init__(self, book, *args, **kwargs):
        super().__init__(*args,**kwargs)
        self.fields["label"].label=BOOKS[book][1]+"名称"
        self.fields["status"]=forms.ChoiceField(label="当前状态",choices=[(s,s) for s in BOOKS[book][2]])
        if book=="staff":
            for key,title in (("area","部门或工位"),("specialty","岗位与技能"),("source","内部账号或工号"),
                              ("next_day","复核日期"),("notes","交接事项与培训计划")):
                self.fields[key].label=title
        elif book=="buyers":
            self.fields["specialty"].label="经营品类和购买需求"

    def clean(self):
        fields=super().clean()
        if fields.get("status") in INACTIVE:
            fields["next_day"]=None
        return fields


def card_for(owner,book,pk):
    try:
        return get_object_or_404(TradeContact,owner=owner,kind=book,pk=uuid.UUID(pk))
    except (ValueError,TypeError,AttributeError):
        raise PermissionDenied


def directory(request, book):
    if book not in BOOKS or not can_view_business_workflows(request.user):
        raise PermissionDenied
    title,label,states=BOOKS[book]
    target=None
    if request.GET.get("order") and book=="suppliers":
        try:
            target=get_object_or_404(TradeOrder,owner=request.user,pk=uuid.UUID(request.GET["order"]))
        except ValueError:
            raise PermissionDenied
    suffix=f"&order={target.pk}" if target else ""
    cards=TradeContact.objects.filter(owner=request.user,kind=book)
    q=request.GET.get("q","").strip()[:96]
    links=list(enumerate(REFERENCES.get(book,[]),1))
    known=set(cards.filter(label__in=[row[0] for _,row in links]).values_list("label",flat=True))
    links=[(i,row) for i,row in links if row[0] not in known]
    seed={}
    selected=None
    if request.GET.get("edit"):
        selected=card_for(request.user,book,request.GET["edit"])
    elif request.GET.get("ref","").isdigit():
        for i,(name,area,specialty,source) in links:
            if str(i)==request.GET["ref"]:
                seed=dict(label=name,area=area,specialty=specialty,source=source)
    form=Card(book,request.POST if request.method=="POST" else None,instance=selected,initial=seed)
    if request.method=="POST" and form.is_valid():
        try:
            with transaction.atomic():
                row=form.save(commit=False)
                if selected:
                    current=cards.select_for_update().get(pk=row.pk)
                    if str(current.version)!=request.POST.get("version"):
                        form.add_error(None,"资料已更新，请重新打开再修改。")
                    row.version=current.version+1
                if not form.errors:
                    row.kind=book
                    row.owner=request.user
                    row.save()
                    return redirect(f"{request.path}?directory={book}&saved=1{suffix}")
        except IntegrityError:
            form.add_error("label","已经有同名资料，请搜索原记录再更新。")
    if q:
        cards=cards.filter(Q(label__icontains=q)|Q(area__icontains=q)|Q(specialty__icontains=q)|Q(notes__icontains=q))
        links=[(i,r) for i,r in links if q.casefold() in " ".join(r).casefold() or
               q.casefold() in ("丝带","织带","礼品带","包装带","リボン","ribbon")]
    from django.core.paginator import Paginator
    page=Paginator(cards.order_by("-updated"),24).get_page(request.GET.get("page"))
    jobs=[]
    if book=="staff":
        from .models import TradeAssignment
        jobs=[(a.order,a.member.username,DUTIES[a.duty]) for a in
              TradeAssignment.objects.filter(order__owner=request.user).select_related("order","member").order_by("-pk")[:100]]
    return render(request,"enterprise_portal/directory.html",dict(target=target,suffix=suffix,book=book,title=title,label=label,form=form,
        links=links,selected=selected,expanded=bool(selected or seed or form.errors or book=="staff" and not page.paginator.count),
        page=page,q=q,inactive=INACTIVE,today=timezone.localdate(),jobs=jobs,saved=request.GET.get("saved") and request.method=="GET"))


def next_task(snapshot):
    """Resume the pending work, including after partial shipments and payments."""
    g=snapshot["groups"]
    if snapshot["released"] or snapshot["can_release"]:
        return "release"
    if snapshot["shipment"]=="已交提单副本":
        return "payment"
    if snapshot["ready"]:
        return "ship"
    if not snapshot["items"]:
        return "design"
    if not snapshot["contract"]:
        return next((k for k in ("offer","labor","cost","draft") if not g[k]),"contract")
    if any(not any(m.details["item"]==item for m in snapshot["materials"].values())
           for item in snapshot["items"]):
        return "material"
    if not snapshot["approved"]:
        return "review"
    if snapshot["phase"]=="待齐料" or any(not m.issued for m in snapshot["materials"].values()):
        return "stock"
    if snapshot["phase"]=="待排产":
        return "plan"
    if snapshot["phase"]=="生产中":
        return "report"
    return "quality" if any("待检" in row.pending or "返工" in row.pending for row in snapshot["items"].values()) else "pack"


def overview(owner):
    orders=TradeOrder.objects.filter(owner=owner)
    rows=[]
    for order in orders.prefetch_related("steps")[:5]:
        snapshot=state(order)
        order.stage=snapshot["phase"]
        order.next_tab=next_task(snapshot)
        order.shipping=order.next_tab in {"quality","pack","ship","payment","release"}
        order.reminder=next(iter(snapshot["alerts"]), "")
        order.outstanding=snapshot["balance"] if snapshot["contract"] else None
        rows.append(order)
    contacts=TradeContact.objects.filter(owner=owner)
    return {"recent":rows,"total":orders.count(),"suppliers":contacts.filter(kind="suppliers").count(),
            "buyers":contacts.filter(kind="buyers").count(),"staff":contacts.filter(kind="staff",status="在岗").count(),
            "due":contacts.filter(next_day__lte=timezone.localdate()).order_by("next_day")[:5]}


def picks(owner, kind):
    return TradeContact.objects.filter(owner=owner,kind=kind).exclude(status__in=INACTIVE).order_by("label")[:250]


def offer_seed(user, ref):
    try:
        row=get_object_or_404(OwnerSupplierReply,pk=uuid.UUID(ref),owner=user,sourcing__owner=user)
    except ValueError:
        raise PermissionDenied
    t=row.terms
    if t.get("unit") not in ("m","yd","pc") or t["currency"]!="CNY" or t["valid_until"]<timezone.localdate().isoformat():
        return {}
    return dict(vendor=t["supplier"],unit={"m":"米","yd":"码","pc":"件"}[t["unit"]],price=t["unit_price"],
                moq=max(Decimal(str(t[k])) for k in ("min_quantity","moq_per_color")),
                reference=(t["reference"]+" · "+t["source_date"])[:180],tax="待确认",reliability=t["lead_time"][:180])


def seed_from_order(user, design_id):
    if not design_id.isdecimal() or len(design_id)>18 or not can_view_business_workflows(user):
        raise PermissionDenied
    row=get_object_or_404(TradeStep,pk=int(design_id),kind="design",order__owner=user)
    d=row.details
    return {"customer_label":row.order.customer,"item_label":d["name"],"quote_unit":"pc",
            "specification":(d["color"]+" "+d["spec"])[:500],"qty":str(d["qty"])}
