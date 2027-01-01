"""Owner-only working contacts. Public references are suggestions, not supplier endorsements."""
import uuid
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlencode
from django import forms
from django.core.exceptions import PermissionDenied
from django.db import transaction, IntegrityError
from django.db.models import Case, Count, Q, OuterRef, Subquery, When
from .models import OwnerCustomerProfile, OwnerCustomerCommunication
from .supplier_checks import offer_block, lead_days
from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from .models import TradeContact, TradeOrder, TradeStep, OwnerSupplierReply
from .trade_logic import state
from .trade_bom import _metres_per_roll
from .trade_units import roll_dimensions, roll_length, in_metres
from .trade_readiness import receipt_conflicts
from .trade_payment_check import valid_payment
from .policy import can_view_business_workflows
from .save_confirmation import confirmed_redirect, consume_confirmation
from .trade_forms import DUTIES
from .trade_supply import SupplyForm, credential_dates, find_material, material_name, supplier_search
from .trade_staff import PeriodForm, SkillReview, StaffingTrial, availability, covering, current_assessment, with_reviews

BOOKS = {
    "suppliers": ("找供应商", "供应商", ("待核实","已询价","已收样","合作中","暂停合作")),
    "buyers": ("找客户", "客户", ("待核实","已联系","洽谈中","已成交","拒绝联系")),
    "staff": ("人员与分工", "员工或班组", ("在岗","候选","待到岗","休假","已离岗")),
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
            for key,title in (("area","部门或工位"),("specialty","岗位与技能"),("source","工号、班组编号或招募来源"),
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
    if book == "staff":
        if any(len(request.GET.getlist(k)) > 1 for k in ("directory", "edit", "staffing", *StaffingTrial.base_fields)):
            raise PermissionDenied
        if any(len(values) != (len(set(values)) if key == "skill_tags" else 1)
               for key, values in request.POST.lists()):
            raise PermissionDenied
    title,label,states=BOOKS[book]
    target=None
    if request.GET.get("order") and book=="suppliers":
        try:
            target=get_object_or_404(TradeOrder,owner=request.user,pk=uuid.UUID(request.GET["order"]))
        except ValueError:
            raise PermissionDenied
    suffix=f"&order={target.pk}" if target else ""
    if "quality_history" in request.GET:
        if book != "suppliers" or request.method != "GET" or len(request.GET.getlist("quality_history")) != 1:
            raise PermissionDenied
        from .supplier_quality import quality_history
        card = card_for(request.user, book, request.GET["quality_history"])
        return render(request, "enterprise_portal/supplier_quality.html", {
            "supplier": card, "suffix": suffix, **quality_history(card, request.GET.get("page")),
        })
    cards=TradeContact.objects.filter(owner=request.user,kind=book)
    q=request.GET.get("q","").strip()[:96]
    edit_suffix = suffix
    if book == "buyers":
        # Carry only the buyer list filters, never a source hint or a previous save receipt.
        filters = {"q": q} if q else {}
        page_number = request.GET.get("page", "")
        if len(page_number) <= 9 and page_number.isascii() and page_number.isdecimal() and int(page_number) > 1:
            filters["page"] = int(page_number)
        if filters:
            edit_suffix = "&" + urlencode(filters)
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
    data = request.POST if request.method == "POST" else None
    if book == "suppliers":
        if any(len(request.GET.getlist(k)) > 1 for k in ("edit", "order", "directory", "ref")):
            raise PermissionDenied
        if data is not None:
            if any(len(values) != 1 for _, values in data.lists()):
                raise PermissionDenied
            if selected:
                data = data.copy()
                for key in ("notes", "area", "next_day"):
                    data.setdefault(key, getattr(selected, key) or "")
    if book == "staff" and not selected:
        seed["status"] = "候选"
    form=Card(book,data,instance=selected,initial=seed)
    supply = SupplyForm(selected, data) if book == "suppliers" else None
    period = PeriodForm(data, instance=getattr(selected, "period", None)) if book == "staff" else None
    assessment = SkillReview(data) if book == "staff" else None
    assessment_valid = assessment is None or assessment.is_valid()
    extra = supply or period
    extra_valid = extra is None or extra.is_valid()
    if request.method=="POST" and form.is_valid() and extra_valid and assessment_valid:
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
                    if extra and any(key in data for key in extra.fields):
                        extra.save_for(row)
                    if assessment is not None:
                        persisted = TradeContact.objects.select_related("period").get(pk=row.pk, owner=request.user, kind="staff")
                        assessment.save_for(persisted)
                    url = f"{request.path}?directory={book}&saved=1{edit_suffix if selected else suffix}"
                    return confirmed_redirect(request, url, key="directory_" + book)
        except IntegrityError:
            form.add_error("label","已经有同名资料，请搜索原记录再更新。")
    supply_note = material = ""
    attention = supply is not None and request.GET.get("attention") == "1"
    if supply:
        cards = cards.select_related("supplier").prefetch_related("supplies")
        if attention:
            limit = timezone.localdate() + timedelta(days=30)
            cards = cards.filter(Q(supplier__license_until__lte=limit) | Q(supplier__qualification_until__lte=limit))
            links = []
        material = material_name(request.GET.get("material", ""))
    staffing = estimate = None
    if period:
        cards = with_reviews(cards)
        staffing = StaffingTrial(request.GET if "staffing" in request.GET else None)
        if staffing.is_valid():
            estimate = staffing.estimate(cards)
    if q:
        condition = Q(label__icontains=q)|Q(area__icontains=q)|Q(specialty__icontains=q)|Q(notes__icontains=q)
        if period:
            condition |= Q(period__employment__icontains=q) | Q(status__icontains=q)
        cards=cards.filter(condition | supplier_search(q)).distinct() if supply else cards.filter(condition)
        links=[(i,r) for i,r in links if q.casefold() in " ".join(r).casefold() or
               q.casefold() in ("丝带","织带","礼品带","包装带","リボン","ribbon")]
    from django.core.paginator import Paginator
    ordering = ("-updated",)
    if material:
        # Summarize the same filtered matches we display. Keep suspended cards in history.
        cards, supply_note = find_material(cards, material, INACTIVE)
        supply_note += " 能否从名录带入只看合作状态，请另核资质有效期、试单范围和量产能力。"
        links = []
        ordering = (Case(When(status__in=INACTIVE, then=1), default=0), "-updated", "pk")
    page=Paginator(cards.order_by(*ordering),24).get_page(request.GET.get("page"))
    if supply:
        for card in page:
            card.date_notice = credential_dates(card)
    jobs=[]
    jobs_page = staff_query = reviews = None
    if book=="staff":
        from django.http import QueryDict
        from .models import TradeAssignment
        now = timezone.localdate()
        if selected:
            reviews = Paginator(selected.staff_reviews.all(), 12).get_page(request.GET.get("review_page"))
        for member in page:
            member.assessment = current_assessment(member)
            member.unavailable = availability(member, now, now)
        assignments = (TradeAssignment.objects.filter(order__owner=request.user)
                       .select_related("order", "member").only("order__number", "member__username", "duty")
                       .order_by("-pk"))
        jobs_page = Paginator(assignments, 100).get_page(request.GET.get("jobs_page"))
        jobs = [(a.order, a.member.username, DUTIES[a.duty]) for a in jobs_page]
        staff_query = QueryDict(mutable=True)
        for key in ("directory", "q", "edit", "page", "jobs_page", "staffing", *staffing.fields):
            if key in request.GET:
                staff_query[key] = request.GET[key]
    return render(request,"enterprise_portal/directory.html",dict(target=target,suffix=suffix,edit_suffix=edit_suffix,book=book,title=title,label=label,form=form,
        supplier_edit_version=(data.get("version", "") if data is not None else getattr(selected, "version", "")),
        supply=supply, attention=attention, material=material, supply_note=supply_note, period=period,
        staffing=staffing, estimate=estimate, jobs_page=jobs_page, staff_query=staff_query,
        assessment=assessment, staff_reviews=reviews,
        links=links,selected=selected,expanded=bool(selected or (seed and book != "staff") or form.errors or (extra and extra.errors) or (assessment and assessment.errors) or book=="staff" and not page.paginator.count),
        page=page,q=q,inactive=INACTIVE,today=timezone.localdate(),jobs=jobs,
        saved=consume_confirmation(request, key="directory_" + book)))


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
    if snapshot.get("payment_issue"):
        # A cash review replaces the phase label, not the production handoff.
        if any(m.shortage for m in snapshot["materials"].values()):
            return "stock"
        plans = snapshot["plans"].values()
        if not plans:
            return "plan"
        if any(p.left for p in plans) or snapshot["items"].keys() - {p.details["item"] for p in plans}:
            return "report"
    if snapshot["phase"]=="待排产":
        return "plan"
    if snapshot["phase"]=="生产中":
        return "report"
    return "quality" if any("待检" in row.pending or "返工" in row.pending for row in snapshot["items"].values()) else "pack"


def followups(owner,through):
    from .customer_outreach import paused_customers
    contacts=TradeContact.objects.filter(owner=owner)
    due = contacts.filter(next_day__lte=through).exclude(status__in=INACTIVE).order_by("next_day", "pk")
    latest = OwnerCustomerCommunication.objects.filter(
        profile_id=OuterRef("pk")).order_by("-happened_on", "-pk").values("next_follow_up_on")[:1]
    planned = OwnerCustomerProfile.objects.filter(
        owner=owner, archived=False, customer__merged_into__isnull=True
    ).exclude(paused_customers(owner)).annotate(
        next_day=Subquery(latest)
    ).filter(next_day__lte=through).select_related("customer").order_by("next_day", "pk")
    return due,planned


def owner_alerts(snapshot):
    """Point to the original entry, without exposing it to assigned colleagues."""
    issue = snapshot.get("payment_issue")
    if not issue:
        return snapshot["alerts"]
    for row in snapshot["rows"]:
        if row.kind == "payment" and not valid_payment(row.details):
            return [f"请核对流水 #{row.pk} 的记账日、方向和金额。"] + [
                note for note in snapshot["alerts"] if note != issue]
    return snapshot["alerts"]


def overview(owner):
    from .customer_breaks import review_label
    from .deadlines import summary
    orders=TradeOrder.objects.filter(owner=owner)
    rows=[]
    for order in orders.prefetch_related("steps")[:5]:
        snapshot=state(order)
        order.stage=snapshot["phase"]
        order.next_tab=next_task(snapshot)
        if order.quote_revision_id and snapshot["items"] and not snapshot["contract"]:
            order.next_tab = "contract"
        order.shipping=order.next_tab in {"quality","pack","ship","payment","release"}
        order.reminder=next(iter(owner_alerts(snapshot)), "")
        conflicts=receipt_conflicts(snapshot)
        if (conflicts and snapshot["shipment"] not in ("已出运", "已交提单副本")
                and not snapshot["payment_issue"] and not snapshot["bank_review"]["hold"]):
            order.stage="验收数量待核对"
            order.reminder=conflicts[0]["note"]
            order.next_tab="stock"
            order.shipping=False
        order.outstanding=snapshot["balance"] if snapshot["contract"] else None
        rows.append(order)
    contacts=TradeContact.objects.filter(owner=owner)
    now = timezone.now()
    today = timezone.localdate(now)
    due,planned=followups(owner,today)
    review_rows = list(planned[:5])
    for profile in review_rows:
        profile.review_label = review_label(profile.details, now)
    # StaffPeriod is one-to-one, so its optional join cannot multiply contacts.
    directory_counts = contacts.aggregate(
        suppliers=Count("pk", filter=Q(kind="suppliers")),
        buyers=Count("pk", filter=Q(kind="buyers")),
        staff=Count("pk", filter=covering(today, today)),
    )
    return {"reminders":summary(owner),"recent":rows,"total":orders.count(), **directory_counts,
            "due":due[:5], "due_count":due.count(),
            "customer_due":review_rows, "customer_due_count":planned.count()}


def picks(owner, kind):
    cards = TradeContact.objects.filter(owner=owner,kind=kind).exclude(status__in=INACTIVE)
    if kind == "staff":
        today = timezone.localdate()
        cards = cards.filter(covering(today, today))
    return cards.order_by("label")[:250]


def selectable(card):
    if card.kind != "staff":
        return card.status not in INACTIVE
    today = timezone.localdate()
    return not availability(card, today, today)


def supplier_group(request, card):
    material = material_name(request.GET.get("supply_for", ""))
    if not material:
        return None
    return card.supplies.filter(material__iexact=material).first()


def bind_supplier(request, data):
    """Called with the order locked. A directory pick pins the version the owner saw."""
    from django.core.exceptions import ValidationError
    card = card_for(request.user, "suppliers", request.GET.get("vendor"))
    card = TradeContact.objects.select_for_update().get(pk=card.pk, owner=request.user, kind="suppliers")
    if not selectable(card):
        raise ValidationError(selection_warning(card))
    if (any(len(request.GET.getlist(k)) > 1 for k in ("vendor", "supply_for", "order", "tab"))
            or "copy" in request.GET
            or request.POST.getlist("vendor_version") != [str(card.version)]
            or len(request.POST.getlist("vendor")) != 1 or data["vendor"] != card.label):
        raise ValidationError("供应商名录选择或资料已变，请回名录重选并核对报价。")
    group = supplier_group(request, card)
    if request.GET.get("supply_for") and not group:
        raise ValidationError("材料规格不匹配，请回名录重选。")
    data.update(supplier_card=str(card.pk), supplier_version=card.version)
    if group:
        data.update(supplier_material=group.material, supplier_primary=group.primary)


def selection_warning(card):
    if card.kind == "suppliers" and card.status == "暂停合作":
        return "这条资料当前不可选，供应商已暂停合作。可回到名录查阅原记录或另选备供。"
    return "这条资料当前不可选，请重新核实状态。"


def offer_import_block(terms, due=None):
    """Only this order form requires a CNY offer in a supported unit."""
    reason = offer_block(terms, due)
    if reason:
        return reason
    if not terms.get("valid_until"):
        return "缺少报价有效期，请先核实。"
    if terms.get("currency") != "CNY":
        return "此回复不是人民币报价，请先取得人民币报价后再带入。"
    if terms.get("unit") not in ("m", "yd", "pc"):
        return "本单只支持米、码或件，请先核实报价单位。"
    return ""


def offer_seed(user, ref, due=None):
    try:
        row=get_object_or_404(OwnerSupplierReply,pk=uuid.UUID(ref),owner=user,sourcing__owner=user)
    except ValueError:
        raise PermissionDenied
    t=row.terms
    if offer_import_block(t, due):
        return {}
    return dict(vendor=t["supplier"],lead=lead_days(t),sample_status=t.get("sample_status", ""),
                delivery_status=t.get("delivery_status", ""),unit={"m":"米","yd":"码","pc":"件"}[t["unit"]],price=t["unit_price"],
                moq=max(Decimal(str(t[k])) for k in ("min_quantity","moq_per_color")),
                reference=(t["reference"]+" · "+t["source_date"])[:180],tax="待确认",reliability=t["lead_time"][:180])


def _inquiry_specification(design):
    """History matches the exact specification. Never drop a known roll length to make it fit."""
    if any(not isinstance(design.get(k), str) or not design[k].strip() for k in ("color", "spec")):
        return "", "请核对款式并补全已确认规格与颜色。"
    spec = design["color"] + " " + design["spec"]
    if any(design.get(k) not in (None, "") for k in ("length", "roll_size", "roll_unit", "length_metres")):
        raw = design.get("length")
        metres = _metres_per_roll(design) if isinstance(raw, str) else None
        issue = "请核对款式中的单卷长度和单位，再填写已确认规格与颜色。"
        if metres is None:
            return "", issue
        _, name_length = roll_dimensions(design["name"])
        _, spec_length = roll_dimensions(design["spec"])
        for label in (name_length or design["name"], spec_length or design["spec"]):
            measure = roll_length(label)
            if measure and in_metres(*measure) != metres:
                return "", issue
        if not (spec_length or design["spec"].strip() == raw.strip()):
            spec += " · 单卷长度 " + raw.strip()
    if len(spec) > 500:
        return "", "规格和颜色超过 500 字，请核对原款式并手填完整的询价要点。"
    return spec, ""


def seed_from_order(user, design_id):
    if not design_id.isdecimal() or len(design_id)>18 or not can_view_business_workflows(user):
        raise PermissionDenied
    row=get_object_or_404(TradeStep,pk=int(design_id),kind="design",order__owner=user)
    d=row.details
    spec, issue = _inquiry_specification(d)
    return {"customer_label":row.order.customer,"item_label":d["name"],"quote_unit":"pc",
            "specification":spec,"specification_issue":issue,"qty":str(d["qty"])}
