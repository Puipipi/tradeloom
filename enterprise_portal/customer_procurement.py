"""Owner-entered document lines for an individual CRM profile. No external lookups."""
import re
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from unicodedata import normalize
from urllib.parse import urlsplit
from uuid import uuid4

from django import forms
from django.utils import timezone

from workbench.customers.service import CustomerError
from workbench.models import ProspectCompany


KINDS = {"bill": "提单", "declaration": "报关单", "purchase": "客户采购单", "plan": "客户年度计划"}
OPERATIONS = {"import_procurement", "add_procurement", "confirm_procurement", "withdraw_procurement"}
UNSUPPORTED = re.compile(
    r"国别统计|市场汇总|国家汇总|匿名数据|仅货代代收|推断|推测|未核实|"
    r"(?:仅为?|只是|只是作为)(?:货代|货运代理|通知方|代理收货|代收方)|"
    r"\b(?:(?:freight[ -])?forwarder|notify(?:[ -]party)?|shipping[ -]agent|agent|consignee)[ -]only\b|"
    r"\b(?:comtrade|dataweb|inferred|guess|anonymous|country totals?|market aggregate)\b", re.I,
)


def _key(text):
    return " ".join(normalize("NFKC", text).casefold().split())


def _known(text):
    value = _key(text)
    return any(c.isalnum() for c in value) and value not in {
        "0", "无", "保密", "未知", "不详", "待确认", "待核实", "匿名", "暂无", "未披露", "推测", "推断",
        "unknown", "anonymous", "undisclosed", "withheld", "redacted", "confidential", "to order",
        "none", "null", "n/a", "na", "tbd", "not available",
    }


def _matches(data, details, shared_name):
    names = {_key(shared_name), _key(details.get("name_en", ""))}
    return (_known(data["buyer"]) and _key(data["buyer"]) in names
            and (not data.get("consignee") or _key(data["consignee"]) in names)
            and _known(data["buyer_tax"]) and _key(data["buyer_tax"]) == _key(details.get("tax_id", "")))


class ProcurementForm(forms.Form):
    kind = forms.ChoiceField(label="企业级原件", choices=[("", "选择单据类型"), *KINDS.items()])
    reference = forms.CharField(label="单据编号", max_length=100)
    line = forms.IntegerField(label="原件行号（单项填 1）", min_value=1, max_value=999999, initial=1)
    source = forms.CharField(label="原件出处与核对位置（文件名、页码等）", max_length=300)
    issued = forms.DateField(label="单据日期", widget=forms.DateInput(attrs={"type": "date"}))
    plan_year = forms.IntegerField(label="计划年度（仅年度计划填写）", min_value=1900, max_value=9999, required=False)
    buyer = forms.CharField(label="原件买方或实际收货企业全名", max_length=200)
    buyer_tax = forms.CharField(label="该法人的税号（核对原件或佐证）", max_length=64)
    proof = forms.CharField(label="法人和买方身份核对依据（含税号出处）", max_length=300)
    shipper = forms.CharField(label="出货人原名（提单必填）", max_length=200, required=False)
    consignee = forms.CharField(label="实际最终收货企业（选填，仅限买方本人，不能填货代或通知方）",
                                max_length=200, required=False)
    supplier = forms.CharField(label="已核实供应商全名（选填）", max_length=200, required=False)
    supplier_proof = forms.CharField(label="供应关系依据（填供应商时必填）", max_length=300, required=False)
    origin = forms.CharField(label="原产国（选填，勿填装运港）", max_length=64, required=False)
    product = forms.CharField(label="品类与规格", max_length=120)
    quantity = forms.DecimalField(label="原件数量（不明留空）", min_value=Decimal("0.0001"),
                                  max_digits=16, decimal_places=4, required=False)
    unit = forms.CharField(label="数量和单价的单位", max_length=24, required=False)
    price = forms.DecimalField(label="原件明确单价（选填）", min_value=Decimal("0.000001"),
                               max_digits=16, decimal_places=6, required=False)
    currency = forms.RegexField(label="单价币种（三位字母）", regex=r"^[A-Za-z]{3}\Z", max_length=3, required=False)
    authorized = forms.BooleanField(label="有权使用该企业原件，已排除代收、货代、匿名、市场汇总和推测")

    def __init__(self, profile, *args):
        super().__init__(*args, auto_id="procurement_%s")
        self.profile = profile
        self.fields["issued"].widget.attrs["max"] = timezone.localdate().isoformat()

    def clean_authorized(self):
        if self.data.get("authorized") != "on":
            raise forms.ValidationError("请先确认企业原件的授权和买方身份。")
        return True

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        for field in ("reference", "source", "proof", "shipper", "supplier", "supplier_proof", "origin", "product", "unit"):
            if data[field] and not _known(data[field]):
                self.add_error(field, "请按原件填写，未知的选填项请留空。")
        for field in ("source", "proof", "supplier_proof"):
            if UNSUPPORTED.search(_key(data.get(field, ""))):
                self.add_error(field, "请填写可核实的企业级证据，不能用市场统计或推测替代。")
        if not _matches(data, self.profile.details, self.profile.customer.display_name):
            self.add_error(None, "请核对档案的共享名称或英文名称，以及同一法人的税号。名称和税号均须一致。")
        if data["consignee"] and (not _known(data["consignee"]) or _key(data["consignee"]) not in {
                _key(self.profile.customer.display_name), _key(self.profile.details.get("name_en", ""))}):
            self.add_error("consignee", "最终收货企业须与已核实的买方同一法人，请核对共享名称或英文名称。")
        if data["issued"] > timezone.localdate():
            self.add_error("issued", "单据日期不能晚于今天。")
        if (data["kind"] == "plan") != bool(data["plan_year"]):
            self.add_error("plan_year", "只有年度计划需要填写计划年度。")
        if data["kind"] == "bill" and not data.get("shipper"):
            self.add_error("shipper", "提单必须注明实际出货人。")
        if bool(data.get("supplier")) != bool(data.get("supplier_proof")):
            self.add_error(None, "请同时填写供应商和关系依据，不能仅凭出货人认定供应商。")
        if bool(data["price"]) != bool(data["currency"]):
            self.add_error(None, "单价与币种请一起填写。")
        if bool(data["quantity"] or data["price"]) != bool(data.get("unit")):
            self.add_error(None, "数量或单价须带单位，无数值请留空。")
        rows = self.profile.details.get("procurement", [])
        if len(rows) >= 200:
            self.add_error(None, "本档案已保存 200 条核对记录，含撤回历史。")
        if "reference" in data and any(
            row["state"] != "withdrawn" and row["kind"] == data["kind"]
            and _key(row["reference"]) == _key(data["reference"]) and row["line"] == data["line"]
            for row in rows
        ):
            self.add_error("reference", "本档案已有该类单据的这一行。请先核对，纠错时撤回原记录。")
        return data

    def record(self):
        data = dict(self.cleaned_data)
        data["issued"] = data["issued"].isoformat()
        data["currency"] = data["currency"].upper()
        for field in ("price", "quantity"):
            data[field] = format(data[field], "f") if data[field] else ""
        self.profile.details.setdefault("procurement", []).append({
            **data, "id": uuid4().hex, "state": "pending", "entered": timezone.localdate().isoformat(),
        })


def review(profile, operation, post):
    row = next((r for r in profile.details.get("procurement", []) if r["id"] == post.get("record_id")), None)
    if not row or row["state"] == "withdrawn" or post.get("checked") != "yes":
        raise CustomerError("invalid_procurement_decision", 409)
    if operation == "confirm_procurement":
        if row["state"] != "pending" or not _matches(row, profile.details, profile.customer.display_name):
            raise CustomerError("procurement_identity_changed", 409)
        row.update(state="confirmed", confirmed=timezone.localdate().isoformat())
    else:
        row.update(state="withdrawn", withdrawn=timezone.localdate().isoformat())


def _number(value):
    return format(value.normalize(), "f")


def _summary(rows):
    # Preserve case-sensitive units, split records of different kinds, never annualize partial coverage.
    groups = defaultdict(list)
    for row in rows:
        year = row["plan_year"] or int(row["issued"][:4])
        groups[(year, row["kind"], row["product"], row["unit"])].append(row)
    for (year, kind, product, unit), items in sorted(groups.items(), reverse=True):
        quantities = [Decimal(r["quantity"]) for r in items if r["quantity"]]
        prices = defaultdict(list)
        for item in items:
            if item["price"]:
                prices[item["currency"]].append(Decimal(item["price"]))
        dates = sorted({date.fromisoformat(r["issued"]) for r in items})
        intervals = [(b - a).days for a, b in zip(dates, dates[1:])]
        yield {
            "year": year, "kind": KINDS[kind], "is_plan": kind == "plan", "product": product, "unit": unit,
            "count": len(items), "total": _number(sum(quantities)) if quantities and kind != "plan" else "",
            "known": len(quantities),
            "prices": [(code, _number(min(values)), _number(max(values))) for code, values in sorted(prices.items())],
            "months": sorted(Counter(d.month for d in dates).items()) if kind != "plan" else [],
            "interval": (min(intervals), max(intervals)) if intervals and kind == "purchase" else None,
            "origins": Counter(r["origin"] for r in items if r["origin"]).most_common(),
            "suppliers": Counter(r["supplier"] for r in items if r["supplier"]).most_common(),
            "items": items,
        }


def _host(url):
    try:
        parts = urlsplit(url)
        if parts.scheme in ("https", "http") and not parts.username and not parts.password:
            return parts.hostname
    except ValueError:
        pass
    return None


def _observed_on(value, fallback):
    try:
        return date.fromisoformat(value)
    except (ValueError, TypeError):
        return fallback


def _leads(profile, shared_name):
    """Display only unverified, same-site contact hints already saved by this owner."""
    site = profile.details.get("website", "").rstrip("/")
    host = _host(site)
    if not host:
        return
    names = {_key(value) for value in (shared_name, profile.details.get("name_en", "")) if _known(value)}
    if not names:
        return
    # Search.updated also changes on unrelated activity. Only the source observation
    # dates can establish whether another search is recycling an old address.
    candidates = ProspectCompany.objects.filter(
        search__owner_key=str(profile.owner_id), website__in=(site, site + "/"),
    ).order_by("-search__updated", "-pk").values("name", "evidence", "search__criteria")
    hints, missing, sources = [], {}, set()
    for index, candidate in enumerate(candidates.iterator(chunk_size=20)):
        if index >= 20 and not sources:
            break
        company = _key(candidate["name"])
        if company not in names or not isinstance(candidate["evidence"], list):
            continue
        for fact in candidate["evidence"]:
            if not isinstance(fact, dict) or fact.get("kind") not in ("contact", "phone"):
                continue
            url, quote = fact.get("url"), fact.get("quote")
            if not isinstance(url, str) or _host(url) != host or not isinstance(quote, str) or not quote.strip():
                continue
            email = fact["kind"] == "contact"
            identity = (fact["kind"], _key(quote) if email else quote)
            source = (company, url, identity)
            if fact.get("unconfirmed_on"):
                if email and (index < 20 or source in sources):
                    day = _observed_on(fact["unconfirmed_on"], date.max)
                    missing[source] = max(missing.get(source, date.min), day)
                continue
            # Keep the original 20-row suggestion window. Older rows can veto a
            # recycled hint but cannot introduce a new one.
            if index < 20:
                if email:
                    sources.add(source)
                day = _observed_on(fact.get("last_seen_on"), date.min)
                hints.append((source, day, {"quote": quote, "url": url, "search": candidate["search__criteria"]}))
    seen = set()
    for source, day, hint in hints:
        identity = source[2]
        if identity in seen or (source in missing and day <= missing[source]):
            continue
        seen.add(identity)
        yield hint
        if len(seen) >= 6:
            return


def _recheck_sources(profile, shared_name):
    """Offer only the existing version-checked action on an exact direct page."""
    from workbench.prospecting import service

    site = profile.details.get("website", "").rstrip("/")
    if profile.archived or not _host(site):
        return
    names = {_key(n) for n in (shared_name, profile.details.get("name_en", "")) if _known(n)}
    rows = ProspectCompany.objects.filter(
        search__owner_key=str(profile.owner_id), search__site__usage="direct", search__market_trial__isnull=True,
        website__in=(site, site + "/"), search__site__url__in=(site, site + "/"),
    ).select_related("search").order_by("-search__updated", "-pk")[:20]
    for row in rows:
        if _key(row.name) not in names or not re.fullmatch(r"[0-9a-f]{64}", row.search.criteria):
            continue
        target = service.email_recheck_target(row.search)
        if target and target[2].pk == row.pk:
            yield {"url": target[1].url, "search": row.search.criteria, "version": target[0]}


def procurement_context(profile, shared_name, *, discovery=True):
    from workbench.prospecting.pages import safe_url
    from .customer_purchase_summary import compare
    from .customer_shipments import COLUMNS, ShipmentImportForm
    entries = profile.details.get("procurement", []) if profile else []
    history, confirmed = [], []
    for row in reversed(entries):
        current = _matches(row, profile.details, shared_name)
        item = {**row, "kind_label": KINDS[row["kind"]], "current": current}
        history.append(item)
        if current and row["state"] == "confirmed":
            confirmed.append(item)
    groups = list(_summary(confirmed))
    site = safe_url(profile.details.get("website", "")) if discovery and profile and not profile.archived else ""
    if "?" in site or len(site) > 1500:
        site = ""
    return {
        "procurement_comparisons": compare(groups),
        "shipment_form": ShipmentImportForm(profile),
        "shipment_header": ",".join(COLUMNS),
        "shipment_tsv": "\t".join(COLUMNS),
        "procurement_rechecks": list(_recheck_sources(profile, shared_name)) if profile and discovery else [],
        "procurement_public_site": site,
        "procurement_form": ProcurementForm(profile),
        "procurement_history": history, "procurement_groups": groups,
        "procurement_count": len(confirmed),
        "procurement_leads": _leads(profile, shared_name) if profile else [],
    }
