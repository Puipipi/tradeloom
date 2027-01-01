"""Owner-specific customer links. A shipping mark is evidence, never an identity key."""
from datetime import date
from uuid import uuid4
from django import forms
from django.db.models import Q
from django.utils import timezone
from workbench.models import Customer
from workbench.customers.service import CustomerError
from .models import BuyerRoute


class BuyerRouteForm(forms.Form):
    buyer = forms.CharField(label="终端买家共享全名或客户 ID", max_length=200)
    mark = forms.CharField(label="唛头或客户代号（选填）", max_length=100, required=False)
    evidence = forms.CharField(label="判断依据（如指令单编号、客户确认日期）", max_length=500)
    confirmed = forms.BooleanField(label="已向客户核实双方关系", required=False)

    def __init__(self, owner, purchaser_id, *args, **kwargs):
        super().__init__(*args,auto_id="route_%s",**kwargs)
        self.owner, self.purchaser_id = owner, purchaser_id

    def clean_buyer(self):
        from .customer_insights import CUSTOMER_ID, _family_ids
        text = self.cleaned_data["buyer"]
        current = Customer.objects.filter(merged_into__isnull=True)
        candidates = current.filter(pk=text) if CUSTOMER_ID.fullmatch(text) else current.filter(display_name=text)
        matches = list(candidates[:2])
        if len(matches) != 1:
            raise forms.ValidationError("未找到唯一客户。请先建档，重名时请填写档案里的客户 ID。")
        buyer = matches[0]
        if buyer.pk == self.purchaser_id:
            raise forms.ValidationError("下单方与终端买家应为两家不同的客户。")
        if BuyerRoute.objects.filter(owner=self.owner,active=True,purchaser_id__in=_family_ids(self.purchaser_id),
                                     buyer_id__in=_family_ids(buyer.pk)).exists():
            raise forms.ValidationError("已登记这条关系。请核对现有记录，纠错时先停用原关系。")
        return buyer


def resolve_parties(routes):
    # A later identity merge may move either end. Fetch only the parents needed at each depth.
    identities = {party.pk:party for row in routes for party in (row.purchaser,row.buyer)}
    parents = {p.merged_into_id for p in identities.values() if p.merged_into_id}
    while parents - identities.keys():
        batch = Customer.objects.in_bulk(parents - identities.keys())
        identities.update(batch)
        parents = {p.merged_into_id for p in batch.values() if p.merged_into_id}

    def root(pk):
        seen = set()
        while identities[pk].merged_into_id:
            if pk in seen:
                raise CustomerError("customer_merge_cycle",409)
            seen.add(pk)
            pk = identities[pk].merged_into_id
        return identities[pk]

    for route in routes:
        route.ordering = root(route.purchaser_id)
        route.terminal = root(route.buyer_id)
        route.conflict = route.ordering.pk == route.terminal.pk
    return routes


def buyer_routes(owner, family):
    return resolve_parties(list(BuyerRoute.objects.filter(
        Q(purchaser_id__in=family) | Q(buyer_id__in=family),owner=owner,active=True
    ).select_related("purchaser","buyer").order_by("-pk")))


def matching_marks(owner, hints):
    """Return candidates for manual review only, including collisions across accounts of a buyer."""
    from django.db.models.functions import Upper
    keys = set()
    for hint in hints:
        code = hint["code"]
        if hint["prefix"]:
            keys.update(code[:length] for length in range(2, len(code)+1))
        else:
            keys.update((code,"SUPPLIER CODE: "+code,"供应商代码："+code))
    if not keys:
        return [], False
    rows = BuyerRoute.objects.filter(owner=owner,active=True).alias(
        normalized=Upper("mark")).filter(normalized__in=keys).select_related(
            "purchaser","buyer").order_by("-confirmed","pk")[:11]
    matches = resolve_parties(list(rows))
    return matches[:10],len(matches)>10


def retire(owner, customer_id, key):
    from .customer_insights import _family_ids
    if not key.isascii() or not key.isdigit() or len(key)>18 or not BuyerRoute.objects.filter(
            owner=owner, purchaser_id__in=_family_ids(customer_id), active=True, pk=key).update(active=False):
        raise CustomerError("profile_changed",409)


def season_route(owner, customer_id, key, *, confirmed=True):
    from .customer_insights import _family_ids
    if not key.isascii() or not key.isdigit() or len(key)>18:
        raise CustomerError("profile_changed",409)
    route = BuyerRoute.objects.select_for_update().filter(
        owner=owner, purchaser_id__in=_family_ids(customer_id), active=True, confirmed=confirmed, pk=key,
    ).exclude(buyer_id__in=_family_ids(customer_id)).first()
    if not route:
        raise CustomerError("profile_changed",409)
    return route


class StartSampleForm(forms.Form):
    season = forms.CharField(label="系列或销售季（同系列每年用同名）", max_length=60)
    started = forms.DateField(label="启动设计或打样的实际日期", widget=forms.DateInput(attrs={"type":"date"}))
    proof = forms.CharField(label="来源（如打样单号）", max_length=200)

    def __init__(self, route, *args):
        super().__init__(*args, auto_id=f"sample_{route.pk}_%s")
        self.route = route
        self.fields["started"].widget.attrs["max"] = timezone.localdate().isoformat()

    def clean(self):
        data = super().clean()
        if not (day:=data.get("started")) or not data.get("season"):
            return data
        name = data["season"] = " ".join(data["season"].split())
        if day > timezone.localdate():
            self.add_error("started", "只记实际发生的日期。")
        elif any(r["season"].casefold()==name.casefold() and r["started"][:4]==str(day.year)
                 and not r.get("void") for r in self.route.sample_history):
            self.add_error("started", "该系列当年的启动日已经登记。纠正日期时请先撤销错记。")
        data["started"] = day.isoformat()
        return data

    def record(self):
        self.route.sample_history.append(dict(self.cleaned_data, id=uuid4().hex))
        self.route.save(update_fields=["sample_history"])


def cancel_sample(route, record_id):
    for row in route.sample_history:
        if row["id"] == record_id and not row.get("void"):
            row["void"] = True
            route.save(update_fields=["sample_history"])
            return
    raise CustomerError("profile_changed",409)


def sample_alerts(history, today):
    """Compare like seasons only. Earlier starts this year already satisfy the check."""
    for alert, _ in _sample_alerts(((row, None) for row in history), today):
        yield alert


def _sample_alerts(records, today):
    """Keep the source of the first actual start when merged records overlap."""
    groups = {}
    for row, link in records:
        day = date.fromisoformat(row["started"])
        if not row.get("void") and day <= today:
            years = groups.setdefault(row["season"].casefold(), {})
            if day.year not in years or row["started"] < years[day.year][0]["started"]:
                years[day.year] = (row, link)
    for events in groups.values():
        if today.year-1 not in events or today.year in events:
            continue
        last, link = events[today.year-1]
        month = date.fromisoformat(last["started"]).month
        if today.month < month:
            continue
        previous = events.get(today.year-2)
        repeated = bool(previous and date.fromisoformat(previous[0]["started"]).month == month)
        yield dict(season=last["season"], last=last["started"], month=month, repeated=repeated), link


def route_context(owner, customer_id, family):
    links = buyer_routes(owner, family)
    for link in links:
        if link.ordering.pk == customer_id and link.confirmed and not link.conflict:
            link.sample_form = StartSampleForm(link)
            link.samples = [r for r in link.sample_history if not r.get("void")]
    return links


def seasonal_review(owner, today):
    from .models import OwnerCustomerProfile
    rows = BuyerRoute.objects.filter(owner=owner,active=True,confirmed=True).exclude(
        sample_history=[]).select_related("purchaser","buyer").order_by("pk")
    links = resolve_parties(list(rows))
    if not links:
        return []
    archived = set(OwnerCustomerProfile.objects.filter(owner=owner,archived=True).values_list("customer_id",flat=True))
    pairs = {}
    for link in links:
        if link.conflict or {link.ordering.pk,link.terminal.pk} & archived:
            continue
        pairs.setdefault((link.ordering.pk, link.terminal.pk), []).append(link)
    result = []
    for routes in pairs.values():
        records = ((row, route) for route in routes for row in route.sample_history)
        for alert, link in _sample_alerts(records, today):
            result.append(dict(alert,route=link))
    return sorted(result,key=lambda r:(not r["repeated"],r["month"],r["season"]))
