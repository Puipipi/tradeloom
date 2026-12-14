"""Authenticated per-order work. Read and write are scoped to the same assignment."""
import uuid
from django import forms
from decimal import localcontext, DecimalException
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction, IntegrityError
from django.db.models import Q
from django.http import Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from workbench.models import OwnerSku
from .email_login import is_verified_enterprise_session
from .models import TradeOrder, TradeStep, TradeAssignment
from .policy import can_view_business_workflows, trade_member
from .trade_forms import SECTIONS, DUTIES, NewOrder, step_form
from .trade_logic import validate, state, require, dec
from .owner_quotes import create_quote, OwnerQuoteError
from .trade_sheets import preview
from . import trade_contacts as contacts
from .models import OwnerSupplierReply

PARTS = {
    "operations": ("生产与采购", "lead design offer labor cost draft contract material review stock plan report assign"),
    "shipping": ("出货与收款", "quality pack ship payment release"),
    "tasks": ("我的待办", "design material review stock report payment"),
}
HINT = {
    "lead":"区分实际采购记录与市场推测。记录联系依据和下次行动，选择拒绝联系后停止本单提醒。",
    "design":"每个款号填一次。收货和排产前可用同一款号更新，改后需要重新核对。",
    "offer":"同款可录入多家工厂。数量不足时请取得补价，若确认免加价则填 0。",
    "labor":"每道工序分别计时。同款同工序按最近一次测算计入成本。",
    "cost":"先登记供应商报价和工时。损耗按额外用量计算，整款费用按实际件数分摊。反推价格仅用于试算。",
    "draft":"请复核数量、币种和成本来源。生成后到「询价与报价」查看和修订，不会自动发给客户。",
    "contract":"记录双方已确认的条件。没有定金填 0。仅在此处登记一次，先核对总额和币种。",
    "material":"每款逐条列物料。不同款请用不同物料批号。收货或排产前同一编号可重新填写。",
    "review":"请逐项对照生产要求、材料和确认样。核对通过后才可收货、领料或排产。",
    "stock":"只登记本单的实际收发，不会改动外部仓库。到货扣掉不合格数，退库不能超过已领数量。",
    "plan":"先排完每一款的所有工序，再填日报。按连续自然日估算，班次和休息日请另行核对。",
    "report":"每次只填新增产量，返工后只把复检合格的件数计入进度。耗料与报废用同一单位。",
    "assign":"填写已创建的普通账号。对方重新进入工作台后只看到分给自己的工作。收回后不能再提交。",
    "pack":"每款记录一组连续箱号，修改请重填同一款号。尾箱未满时请单独称重。",
    "quality":"生产完成后填写。发现问题先记待返工，复检通过后再安排出货。",
    "ship":"按实际进度依次登记订舱、报关、出运和交提单副本。这里只记录结果，不代办手续。",
    "payment":"仅登记已经核实的本币种流水，一笔一号。支出不冲减应收货款。",
    "release":"提单副本已交且实收与合同相符时才可登记。仍须人工向货代办理。",
}


def make_draft(order, data, snapshot):
    row = next(r for r in snapshot["groups"]["cost"] if str(r.pk)==data["cost"])
    cost = row.details
    require(cost["source"]=="供应商实报", "反推估价不能生成正式报价草稿，请先核实工厂报价。")
    require(not any(r.pk>row.pk and r.kind in ("design","labor","offer","cost")
                    and r.details.get("item")==cost["item"] for r in snapshot["rows"]), "款式、询价或工时已更新，请选最新测算。")
    require(not any(r.details["cost"]==data["cost"] for r in snapshot["groups"]["draft"]), "这次测算已经生成过草稿。")
    today, valid = timezone.localdate().isoformat(), data["valid"].isoformat()
    raw = dict(customer_label=order.customer, item_label=(cost["item"]+" · "+snapshot["items"][cost["item"]].details["name"])[:200], quote_unit="件",
               quote_currency=order.currency, basis_currency=order.currency, quote_date=today,
               valid_until=valid, basis_date=timezone.localdate(row.created).isoformat(), basis_valid_until=valid,
               basis_evidence=f'内部测算 {order.number} / {row.pk} · {cost["basis"]}', price_precision="4",
               quantity_1=str(cost["qty"]), cost_1=cost["unit_cost"], margin_1=cost["margin"])
    draft, _, _ = create_quote(order.owner, raw, uuid.uuid4().hex)
    return dict(cost=data["cost"], valid=valid, draft=str(draft.pk), result="已保存到询价与报价 · "+cost["item"])


def assign(order, data):
    member = get_user_model().objects.filter(username=data["member"]).first()
    args = dict(order=order, member=member, duty=data["duty"])
    if data["method"]=="撤回":
        require(member and TradeAssignment.objects.filter(**args).delete()[0], "没有这项分配，请核对账号。")
    else:
        require(member and trade_member(member), "请填写可用的普通同事账号。")
        require(TradeAssignment.objects.get_or_create(**args)[1], "这项工作已经分配。")
    return dict(data, result=data["method"]+" · "+DUTIES[data["duty"]])


def choices_for(s):
    return dict(item=[(k,k+" · "+v.details["name"]) for k,v in s["items"].items()],
                material=[(k,k+" · "+v.details["name"]) for k,v in s["materials"].items()],
                plan=[(k,v.details["item"]+" · "+v.details["process"]+" / "+v.details["station"]) for k,v in s["plans"].items()],
                offer=[(str(r.pk),f'{r.details["item"]} · {r.details["vendor"]} · {r.details["price"]} 元 / {r.details["unit"]} · #{r.pk}')
                       for r in reversed(s["groups"]["offer"])],
                cost=[(str(r.pk),r.details["item"]+" · "+r.details["result"]+" #"+str(r.pk))
                      for r in reversed(s["groups"]["cost"])])


def save_step(request, order, tab, limited):
    with transaction.atomic(), localcontext() as ctx:
        ctx.prec = 64
        current = TradeOrder.objects.select_for_update().get(pk=order.pk)
        if limited:
            if not trade_member(request.user) or not current.assignments.filter(member=request.user,duty=tab).exists():
                raise PermissionDenied
        elif current.owner_id!=request.user.pk or not can_view_business_workflows(request.user):
            raise PermissionDenied
        require(str(current.revision)==request.POST.get("revision"),"本单已更新，请刷新后核对最新记录再提交。")
        s = state(current)
        form = step_form(tab,choices_for(s),request.POST)
        if not form.is_valid():
            return form
        data = form.cleaned_data
        if tab=="draft":
            details = make_draft(current,data,s)
        elif tab=="assign":
            details = assign(current,data)
        else:
            details = validate(current,data,tab,s)
        TradeStep.objects.create(order=current, actor=request.user, kind=tab, details=details)
        current.revision += 1
        current.save(update_fields=["revision","updated"])


def order_context(request, order, tab, limited, ctx):
    s = state(order)
    picks = choices_for(s)
    initial = {k:v[0][0] for k,v in picks.items()
               if len(v)==1 and isinstance(SECTIONS[tab][1].get(k), forms.ChoiceField)}
    if tab=="cost":
        if order.currency=="CNY":
            initial["exchange"]=1
    if not limited:
        if tab=="offer":
            ctx["recent_replies"]=OwnerSupplierReply.objects.filter(owner=request.user,sourcing__owner=request.user).order_by("-created_at")[:12]
            if request.GET.get("reply"):
                seed=contacts.offer_seed(request.user,request.GET["reply"])
                if seed:
                    ctx["seeded"]=True
                    initial.update(seed)
                else:
                    ctx["warning"]="只可带入有效期内的人民币报价，请核对币种、单位及有效期。"
        if tab in ("offer","material","plan","report"):
            key,kind,field=("vendor","suppliers","vendor") if tab in ("offer","material") else ("staff","staff","operator")
            ctx["suggestions"]=contacts.picks(request.user,kind)
            ctx["suggest_field"]=field
            if request.GET.get(key):
                selected=contacts.card_for(request.user,kind,request.GET[key])
                if selected.status not in contacts.INACTIVE:
                    initial[field]=selected.label
                else:
                    ctx["warning"]="这条资料当前不可选，请重新核实状态。"
        if tab=="material" and len(s["items"])==1 and len(s["groups"]["cost"])==1 and not s["materials"]:
            last=s["groups"]["cost"][0].details
            chosen=next((r.details for r in s["groups"]["offer"] if str(r.pk)==last["offer"]),None)
            if chosen:
                initial.update(item=last["item"],vendor=chosen["vendor"],unit=chosen["unit"],unit_price=chosen["price"],
                               usage=last["usage"],tax=chosen["tax"])
                ctx["material_seed"]=True
        if tab=="ship":
            stages=["已订舱","已报关","已出运","已交提单副本"]
            if len(s["groups"]["ship"])<4:
                initial["stage"]=stages[len(s["groups"]["ship"])]
    if tab in {"design","offer","labor","cost","material","pack","lead"}:
        source = next((r for r in s["groups"][tab] if str(r.pk)==request.GET.get("copy")),None)
        if source and (not limited or source.actor_id==request.user.pk):
            initial = source.details
    if tab=="design" and not limited:
        catalog = OwnerSku.objects.filter(owner=request.user,active=True)
        ctx["catalog"] = catalog.order_by("sku")[:500]
        sku = catalog.filter(pk=request.GET.get("sku","")).first()
        if sku:
            initial = {"item":sku.sku, "name":sku.name, "width":sku.size+" "+sku.material}
    if request.method=="POST":
        if request.POST.get("action")=="preview" and tab in ("design","material","labor","cost","pack"):
            ctx["preview"] = preview(request.FILES.get("sheet"),tab)
        elif request.POST.get("action")=="prefill" and tab in ("design","material","labor","cost","pack"):
            initial = {k:request.POST.get(k,"") for k in SECTIONS[tab][1] if k in request.POST}
        else:
            ctx["form"] = save_step(request, order, tab, limited)
            if ctx["form"] is None:
                return redirect(f"{request.path}?order={order.pk}&tab={tab}&saved=1")
    ctx["form"] = ctx.get("form") or step_form(tab,picks,initial=initial)
    if ctx.get("suggest_field"):
        ctx["form"].fields[ctx["suggest_field"]].widget.attrs["list"]="trade-picks"
    return None


@never_cache
@csrf_protect
@require_http_methods(["GET","POST"])
def trade_page(request, *, part):
    user = request.user
    if not is_verified_enterprise_session(request) or request.headers.get("Sec-Fetch-Site") in {"cross-site","same-site"}:
        raise PermissionDenied
    title, allowed = PARTS[part]
    limited = part=="tasks"
    if limited:
        if not trade_member(user):
            raise PermissionDenied
        orders = TradeOrder.objects.filter(assignments__member=user).distinct()
        if not orders.exists():
            raise PermissionDenied
    else:
        if not can_view_business_workflows(user):
            raise PermissionDenied
        orders = TradeOrder.objects.filter(owner=user)
    ctx = dict(title=title,part=part,limited=limited,new=NewOrder(),today=timezone.localdate())
    if "directory" in request.GET:
        if part!="operations":
            raise PermissionDenied
        return contacts.directory(request,request.GET["directory"])
    if part=="operations":
        ctx["buyers"]=contacts.picks(user,"buyers")
        ctx["new"].fields["customer"].widget.attrs["list"]="buyer-picks"
        ctx["new_open"]=bool(request.GET.get("new") or request.GET.get("buyer"))
        if request.GET.get("buyer"):
            buyer=contacts.card_for(user,"buyers",request.GET["buyer"])
            if buyer.status in contacts.INACTIVE:
                raise PermissionDenied
            ctx["new"].initial.update(customer=buyer.label,market=buyer.area)
        if not request.GET.get("order"):
            if request.GET.get("vendor") or request.GET.get("staff"):
                field,book,step=("vendor","suppliers","offer") if request.GET.get("vendor") else ("staff","staff","plan")
                ctx["selection"]=card=contacts.card_for(user,book,request.GET[field])
                ctx["params"]=f"&tab={step}&{field}={card.pk}"
            elif request.GET.get("step") in {"cost", "material", "stock", "documents"}:
                ctx["step"] = request.GET["step"]
                ctx["params"] = "&tab=" + ctx["step"]
    ref = request.GET.get("order","")
    if not ref:
        if request.method=="POST":
            if part!="operations":
                raise PermissionDenied
            form = ctx["new"] = NewOrder(request.POST)
            if form.is_valid():
                try:
                    with transaction.atomic():
                        order = TradeOrder.objects.create(owner=user,**form.cleaned_data)
                    return redirect(f"{request.path}?order={order.pk}&tab=design")
                except IntegrityError:
                    form.add_error("number","单号已使用，请打开原单或换一个新编号。")
        q=ctx["q"]=request.GET.get("q","").strip()[:100]
        if q:
            condition=Q(number__icontains=q)
            if not limited:
                condition |= Q(customer__icontains=q)
            orders=orders.filter(condition)
        from django.core.paginator import Paginator
        page=ctx["page"]=Paginator(orders.prefetch_related("steps"),20).get_page(request.GET.get("page"))
        for o in page:
            if limited:
                o.work="、".join(DUTIES[a.duty] for a in o.assignments.filter(member=user))
            else:
                s=state(o)
                o.work=s["phase"]
                o.status=s["shipment"] if s["shipment"]!="未订舱" and s["shipment"]!=o.work else ""
                o.notices=s["alerts"][:3]
                o.next=s["lead"].get("next_date")
                o.balance=s["balance"] if s["contract"] else None
    else:
        try:
            order=ctx["order"]=get_object_or_404(orders,pk=uuid.UUID(ref))
        except ValueError:
            raise Http404
        if not limited and request.GET.get("tab") == "documents":
            from .trade_documents import documents
            return documents(request, order)
        tabs = allowed.split()
        if limited:
            duties=set(order.assignments.filter(member=user).values_list("duty",flat=True))
            tabs=[t for t in tabs if t in duties]
        if not tabs:
            raise PermissionDenied
        tab=ctx["tab"]=request.GET.get("tab",tabs[0])
        if tab not in tabs:
            raise PermissionDenied
        ctx.update(tabs=[(k,SECTIONS[k][0]) for k in tabs],heading=SECTIONS[tab][0],hint=HINT[tab])
        try:
            result=order_context(request,order,tab,limited,ctx)
            if result is not None:
                return result
        except (ValidationError, OwnerQuoteError, DecimalException) as exc:
            ctx["warning"]=" ".join(exc.messages) if isinstance(exc,ValidationError) else (
                str(exc) if isinstance(exc,OwnerQuoteError) else "数值过大，请核对数量与金额。")
            ctx["form"]=step_form(tab,choices_for(state(order)),request.POST)
        s=state(order)
        if not limited:
            ctx.update(s)
            ctx["assignments"]=[(a.member.username,DUTIES[a.duty]) for a in order.assignments.select_related("member")]
            ctx["total"]=[sum(dec(r.details[k]) for r in s["packs"].values()) for k in ("boxes","cbm","sum_net","sum_gross")]
        elif tab in ("review","stock","material"):
            ctx["materials"]=s["materials"]
            if tab in ("review","material"):
                ctx["items"]=s["items"]
        elif tab=="design":
            ctx["items"]=s["items"]
        elif tab=="report":
            ctx["plans"]=s["plans"]
        elif tab=="payment":
            ctx.update(paid=s["paid"],balance=s["balance"],contract=s["contract"])
        if not limited and tab in ("plan","report") and s["plans"]:
            from .trade_logic import schedule_collisions
            ctx["alerts"].extend(schedule_collisions(order,s))
        ctx["saved"]=request.GET.get("saved") and request.method=="GET"
        if not limited:
            next_step = dict(design="offer", offer="labor", labor="cost", cost="draft", draft="contract",
                             contract="material", material="review", review="stock", stock="plan", plan="report",
                             report="quality", quality="pack", pack="ship", payment="release").get(tab)
            if tab=="stock" and any(not r.issued for r in s["materials"].values()):
                next_step="stock"
            if tab=="ship":
                next_step="payment" if s["shipment"]=="已交提单副本" else "ship"
            if tab=="review" and not s["approved"]:
                next_step="material"
            if tab=="quality" and s["groups"]["quality"] and s["groups"]["quality"][-1].details["decision"]=="待返工":
                next_step="quality"
            if tab=="payment" and not s["can_release"]:
                next_step=None
            if next_step:
                ctx["next_step"]=next_step
                ctx["next_title"]=SECTIONS[next_step][0]
                ctx["next_shipping"]=next_step in PARTS["shipping"][1].split()
        history=[]
        for row in reversed(s["groups"][tab]):
            if limited and row.actor_id!=user.pk:
                continue
            row.pairs=[(field.label,dict(field.choices).get(row.details[k],row.details[k]) if hasattr(field,"choices") else row.details[k])
                       for k,field in SECTIONS[tab][1].items() if row.details.get(k) not in (None,"") and k!="confirm"]
            history.append(row)
        ctx.update(history=history,copyable=tab in {"design","offer","labor","cost","material","pack","lead"},
                   sheets=tab in {"design","material","pack","labor","cost"})
    return render(request,"enterprise_portal/trade.html",ctx)
