from __future__ import annotations

import secrets
from decimal import DecimalException
import re

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import OperationalError, transaction
from django.db.models import Q
from django.core.paginator import Paginator
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from .email_login import is_verified_enterprise_session
from .save_confirmation import confirmed_redirect, consume_confirmation
from .models import BusinessQuoteDraft, OwnerCustomerEvidenceReview, OwnerMarketTrial, TradeStep
from .customer_evidence import (
    CustomerEvidenceError, owner_inquiry_quote_seed, verify_owner_inquiry_quote_source,
)
from .owner_quotes import OwnerQuoteError, create_quote, quote_date_status, quote_snapshot_digest
from . import quote_working
from .trade_forms import order_currency_issue
from .trade_price_trial import checked_cost_basis
from .trade_quote import has_handoff_values
from .owner_quote_erp import (
    OwnerQuoteErpError,
    create_or_reconcile_owner_quote_draft,
    reconcile_owner_quote_link,
)
from workbench.models import OwnerQuoteErpDraftLink
from workbench.models import ProspectCompany, ProspectSearch
from .policy import capability_policy, is_enterprise_owner, can_view_business_workflows
from . import trade_domains
from .owner_supplier_quotes import (
    add_supplier_reply, create_customer_quote, create_sourcing,
)
from .models import OwnerQuoteSourcing

_FIELDS = {
    "customer_label", "item_label", "quote_unit", "quote_currency", "quote_date", "valid_until",
    "basis_evidence", "basis_date", "basis_valid_until", "basis_currency", "price_precision",
    *(f"{field}_{i}" for i in range(1, 6) for field in ("quantity", "cost", "margin")),
}
_MARKET_SOURCE_SALT = "tradeloom.owner-quote.market-prospect.v1"
_MARKET_SOURCE_MAX_AGE = 60 * 60
_INQUIRY_SOURCE_SALT = "tradeloom.owner-quote.customer-inquiry.v1"
_INQUIRY_SOURCE_MAX_AGE = 60 * 60
_PROSPECTS_PER_PAGE = 50


def _market_source_snapshot(owner, trial, search, candidate):
    sku = trial.sku
    saved_sku = (trial.basis or {}).get("sku") or {}
    snapshot = {
        "type": "owner_market_trial_selected_prospect.v1",
        "owner_id": str(owner.pk),
        "trial_id": trial.pk,
        "sku_id": sku.pk,
        "sku_code": saved_sku.get("code") or sku.sku,
        "sku_label": saved_sku.get("name") or sku.name or sku.sku,
        "country": trial.country,
        "window_start": trial.window_start.isoformat(),
        "window_end": trial.window_end.isoformat(),
        "search_id": search.pk,
        "search_criteria": search.criteria,
        "search_mode": search.mode,
        "search_product": search.product,
        "search_market": search.market,
        "candidate_id": candidate.pk,
        "candidate_label": candidate.name,
        "candidate_evidence_present": True,
        "candidate_evidence_digest": quote_snapshot_digest(candidate.evidence),
    }
    if search.market_trial_id is not None:
        snapshot["search_trial_id"] = search.market_trial_id
    return snapshot


def _verified_market_source(owner, token):
    try:
        source = signing.loads(token, salt=_MARKET_SOURCE_SALT, max_age=_MARKET_SOURCE_MAX_AGE)
    except signing.BadSignature as exc:
        raise OwnerQuoteError("市场来源已失效，请重新选择来源。") from exc
    if not isinstance(source, dict) or source.get("owner_id") != str(owner.pk):
        raise OwnerQuoteError("市场来源不属于当前账号，请重新选择来源。")
    trial = OwnerMarketTrial.objects.filter(owner=owner, pk=source.get("trial_id"), sku__owner=owner).select_related("sku").first()
    search = ProspectSearch.objects.select_for_update().filter(pk=source.get("search_id"), owner_key=str(owner.pk)).first()
    if (trial is None or search is None or search.criteria != source.get("search_criteria")
            or search.market_trial_id not in (None, trial.pk)):
        raise OwnerQuoteError("市场或搜索来源已变化，请重新选择来源。")
    candidate = ProspectCompany.objects.select_for_update().filter(pk=source.get("candidate_id"), search=search).first()
    if candidate is None or not isinstance(candidate.evidence, list) or not candidate.evidence:
        raise OwnerQuoteError("所选潜在客户已没有可用来源依据，请重新选择。")
    current = _market_source_snapshot(owner, trial, search, candidate)
    if current != source:
        raise OwnerQuoteError("所选来源资料已变化，请刷新后重新选择。")
    return current


def _market_source_for_create(owner, token, request_key):
    prior = BusinessQuoteDraft.objects.filter(owner=owner, create_request_key=request_key).first()
    if prior:
        revision = prior.revisions.filter(revision=1, owner=owner).first()
        try:
            submitted = signing.loads(token, salt=_MARKET_SOURCE_SALT)
        except signing.BadSignature:
            submitted = None
        if revision and isinstance(submitted, dict) and submitted == revision.snapshot.get("origin"):
            # An exact retry resolves to its immutable original even if its live prospect later changes.
            return submitted
    return _verified_market_source(owner, token)


def _inquiry_source_for_create(owner, token, request_key):
    prior = BusinessQuoteDraft.objects.filter(owner=owner, create_request_key=request_key).first()
    try:
        source = signing.loads(token, salt=_INQUIRY_SOURCE_SALT,
                              max_age=None if prior else _INQUIRY_SOURCE_MAX_AGE)
    except signing.BadSignature as exc:
        raise OwnerQuoteError("询盘来源已失效，请从客户资料页重新打开。") from exc
    if not isinstance(source, dict) or source.get("type") != "owner_customer_inquiry_review.v1":
        raise OwnerQuoteError("询盘来源无效，请从客户资料页重新打开。")
    if prior:
        revision = prior.revisions.filter(revision=1, owner=owner).first()
        if revision and source == revision.snapshot.get("origin"):
            return source
    try:
        return verify_owner_inquiry_quote_source(owner, source)
    except (CustomerEvidenceError, PermissionDenied) as exc:
        raise OwnerQuoteError("询盘复核或工作簿来源已变化，请返回客户资料页重新确认。", status=409) from exc


def _market_prospects(owner, trial):
    return ProspectCompany.objects.filter(
        Q(search__market_trial__isnull=True) | Q(search__market_trial=trial),
        search__owner_key=str(owner.pk),
        evidence__0__isnull=False,
    ).exclude(evidence=[])


def _market_quote_context(request, trial, *, candidate=None, page_number=1, error="", status=200):
    prospects = _market_prospects(request.user, trial).select_related("search").only(
        "pk", "name", "search_id", "search__mode", "search__product",
        "search__market", "search__updated",
    ).order_by(
        "-search__updated", "search__criteria", "name", "pk",
    )
    page = Paginator(prospects, _PROSPECTS_PER_PAGE).get_page(page_number)
    choices = [{
        "id": item.pk,
        "name": item.name,
        "mode": item.search.mode,
        "product": item.search.product,
        "market": item.search.market,
        "updated": item.search.updated,
    } for item in page.object_list]
    source = None
    source_token = ""
    initial = None
    if candidate is not None:
        source = _market_source_snapshot(request.user, trial, candidate.search, candidate)
        source_token = signing.dumps(source, salt=_MARKET_SOURCE_SALT, compress=True)
        initial = {
            "customer_label": source["candidate_label"][:160],
            "item_label": source["sku_label"][:200],
            "quote_unit": "",
            "quote_currency": "CNY",
            "quote_date": timezone.localdate().isoformat(),
            "valid_until": "",
            "basis_evidence": "",
            "basis_date": "",
            "basis_valid_until": "",
            "basis_currency": "CNY",
            "price_precision": "2",
        }
    return render(request, "enterprise_portal/owner_quote_market_start.html", {
        "trial": trial, "choices": choices, "candidate_page": page, "selected_candidate": candidate,
        "source": source, "source_token": source_token, "initial": initial,
        "tier_rows": [{"number": i, "quantity": "", "cost": "", "margin": ""} for i in range(1, 6)],
        "request_key": secrets.token_hex(16), "today": timezone.localdate().isoformat(),
        "error": error,
    }, status=status)


@login_required
@require_http_methods(["GET"])
@never_cache
@trade_domains.phase_writes
def owner_quote_market_start(request, trial_id):
    if not is_verified_enterprise_session(request):
        from django.contrib.auth.views import redirect_to_login
        return redirect_to_login(request.get_full_path())
    caps = capability_policy(request.user)
    if not is_enterprise_owner(request.user) or not caps["quotation_data"]:
        return HttpResponseForbidden("只有已验证的企业老板可以使用个人报价草稿。")
    if not trade_domains.for_owner(request.user.pk).sales:
        return trade_domains.unavailable(request)
    if set(request.GET) - {"candidate", "page"} or any(len(request.GET.getlist(key)) != 1 for key in request.GET):
        from django.http import HttpResponseBadRequest
        return HttpResponseBadRequest("查询参数无效，请重新打开市场试验。")
    trial = OwnerMarketTrial.objects.filter(owner=request.user, pk=trial_id, sku__owner=request.user).select_related("sku").first()
    if trial is None:
        raise Http404
    page_number = request.GET.get("page", "1")
    if not page_number.isascii() or not page_number.isdecimal() or len(page_number) > 7 or int(page_number) < 1:
        raise Http404
    candidate = None
    candidate_id = request.GET.get("candidate", "")
    if candidate_id:
        if not candidate_id.isascii() or not candidate_id.isdecimal() or len(candidate_id) > 18 or int(candidate_id) < 1:
            raise Http404
        candidate = _market_prospects(request.user, trial).filter(pk=candidate_id).select_related("search").first()
        if candidate is None or not isinstance(candidate.evidence, list) or not candidate.evidence:
            raise Http404
    return _market_quote_context(request, trial, candidate=candidate, page_number=page_number)


def _initial(snapshot=None):
    if snapshot is None:
        today = timezone.localdate()
        return {"quote_date": today.isoformat(), "quote_currency": "CNY", "basis_currency": "CNY", "price_precision": "2"}
    result = {key: snapshot.get(key, "") for key in (
        "customer_label", "item_label", "quote_unit", "quote_currency", "quote_date", "valid_until",
        "basis_evidence", "basis_date", "basis_valid_until", "basis_currency",
    )}
    result["price_precision"] = str(snapshot.get("calculation", {}).get("precision", ""))
    tiers = snapshot.get("calculation", {}).get("tiers", [])
    for i in range(1, 6):
        tier = tiers[i - 1] if i <= len(tiers) else {}
        result[f"quantity_{i}"] = tier.get("quantity", "")
        cost = tier.get("unit_cost", "")
        # The supplier snapshot stores 28 decimal places. Remove only padding in the editable copy.
        if snapshot.get("supplier_basis") and isinstance(cost, str) and re.fullmatch(r"[0-9]+\.[0-9]+", cost):
            cost = cost.rstrip("0").rstrip(".")
        result[f"cost_{i}"] = cost
        result[f"margin_{i}"] = tier.get("target_margin_percent", "")
    return result


def _review_cost(value):
    """Abbreviate display only. The full saved cost remains in the audit details."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+", value):
        return value
    whole, fraction = value.split(".")
    fraction = fraction.rstrip("0")
    if len(fraction) <= 8:
        return f"{whole}.{fraction}" if fraction else whole
    if whole == "0" and fraction[:8] == "00000000":
        return "<0.00000001"
    return f"{whole}.{fraction[:8]}…"


def _draft_list(request, draft):
    owned = BusinessQuoteDraft.objects.filter(owner=request.user).order_by("-updated_at", "id")
    paginator = Paginator(owned, 50)
    page_number = request.GET.get("quotes_page")
    # Search links, resumed edits and failed submissions have no list page.
    if draft is not None and page_number is None and paginator.num_pages > 1:
        preceding = owned.filter(
            Q(updated_at__gt=draft.updated_at) | Q(updated_at=draft.updated_at, pk__lt=draft.pk)
        ).count()
        page_number = preceding // paginator.per_page + 1
    draft_page = paginator.get_page(page_number)
    drafts = list(draft_page)
    from django.db.models import F
    from .models import BusinessQuoteRevision
    labels = BusinessQuoteRevision.objects.filter(
        owner=request.user, draft__in=drafts, revision=F("draft__latest_revision"),
    ).values_list("draft_id", "snapshot__customer_label", "snapshot__item_label")
    names = {pk: (customer, product) for pk, customer, product in labels}
    for item in drafts:
        item.display_customer, item.display_product = names.get(item.pk,("", ""))
    return draft_page, drafts


def _entered_tiers(fields):
    """Keep original input slots, including partial rows. Never price an unsaved tier."""
    rows = []
    for i in range(1, 6):
        qty, cost, margin = (fields.get(f"{name}_{i}", "").strip() for name in ("quantity", "cost", "margin"))
        if qty or cost or margin:
            rows.append({"number": i, "quantity": qty, "unit_cost": cost, "target_margin_percent": margin})
    return rows


def _quote_reread(history, base, latest, fields, copy=None):
    groups = []
    if copy:
        groups.append({"label": "最新暂存版本", "version": copy.version, "quote": copy.fields,
                       "rows": _entered_tiers(copy.fields)})
    else:
        for label, number in (("原报价版本", base), ("最新报价版本", latest)):
            saved = next((rev for rev in history if str(rev.revision) == str(number)), None)
            snapshot = saved.snapshot if saved else {}
            groups.append({"label": label, "version": saved.revision if saved else None, "quote": snapshot,
                           "rows": snapshot.get("calculation", {}).get("tiers")})
    return {"groups": groups, "copy": copy, "entered": len(_entered_tiers(fields))}


def _same_trade_layout(before, after, cost, offer):
    """Compare generated boundaries only. Reference, basis and unit may themselves contain dots."""
    basis = cost.details.get("basis")
    reference = offer.details.get("reference") or "凭据待核对"
    unit = offer.details.get("unit")
    if not all(isinstance(s, str) and s.strip() for s in (before, after, basis, reference, unit)):
        return False
    marker = f" · {basis} · 供应商报价 #{offer.pk} · {reference} · "
    heading, found, fees = before.partition(marker)
    order, slash, number = heading.rpartition(" / ")
    if not found or not slash or number != str(cost.pk) or not fees:
        return False

    separator = r"\s*(?:[·,，;；•]\s*)?"
    # The unit is repeated in price, inquiry and billing text. Never split a separator inside it.
    chunks = (separator.join(map(re.escape, part.split(" · "))) for part in fees.split(unit))
    fee_pattern = re.escape(unit).join(chunks)
    parts = [re.escape(order) + r"\s*/\s*" + number, re.escape(basis), rf"供应商报价\s*#{offer.pk}",
             re.escape(reference), fee_pattern]
    return re.fullmatch(separator.join(parts), after) is not None


def _trade_copy_issue(owner, selected, history, *, sheet_notice=None):
    """Check the saved trade source, never the latest offer or words in a customer note."""
    def basis_text(row):
        # Wrapping the same evidence in the revision form does not resolve a pending source.
        value = row.snapshot.get("basis_evidence")
        return " ".join(value.split()) if isinstance(value, str) else value

    original = next((row for row in history if row.revision == 1), None)
    if not original:
        return ""
    before, after = basis_text(original), basis_text(selected)

    links = list(TradeStep.objects.filter(order__owner=owner, kind="draft",
                                          details__draft=str(selected.draft_id)).only("order_id", "details")[:2])
    if not links:
        return ""  # Ordinary owner quotes need no trade order.
    missing = "原测算与供应商报价的关联不完整，请核对原始记录。"
    unlinked = missing if before == after else ""
    if len(links) != 1:
        return unlinked
    link = links[0]
    steps = TradeStep.objects.filter(order_id=link.order_id)

    def previous(row, key):
        value = str(row.details.get(key, ""))
        if re.fullmatch(r"[1-9][0-9]{0,18}", value) and int(value) < row.pk:
            return steps.filter(pk=int(value), kind=key).first()

    cost = previous(link, "cost")
    if not cost or not isinstance(cost.details, dict) or cost.details.get("source") != "供应商实报":
        return unlinked
    offer = previous(cost, "offer")
    item = cost.details.get("item")
    if not offer or not isinstance(offer.details, dict) or not isinstance(item, str) or not item:
        return unlinked
    if before != after and not _same_trade_layout(
            original.snapshot.get("basis_evidence"), selected.snapshot.get("basis_evidence"), cost, offer):
        return ""  # Preserve separately entered owner bases.
    # The read-only sheet route requires the cost's own actor. Its notice concerns the original input only.
    if (sheet_notice is not None and cost.actor_id == owner.pk
            and original.payload_digest == quote_snapshot_digest(original.snapshot)):
        from .trade_views import _saved_sheet_source
        source = _saved_sheet_source(cost)
        if source and source["cache_warning"]:
            sheet_notice.update(order_id=link.order_id, step=cost.pk, warning=source["cache_warning"])

    design = steps.filter(kind="design", pk__lt=cost.pk, details__item=item).order_by("-pk").first()
    try:
        checked_cost_basis(cost.details, offer.details, design, currency=original.snapshot.get("quote_currency"))
    except ValidationError as exc:
        return exc.messages[0]
    except DecimalException:
        return missing
    return ""


def _context(request, *, draft=None, selected_revision=None, initial=None, new_initial=None,
             source_token="", market_origin=None, inquiry_origin=None, source_error=False,
             new_request_key=None, error="", status=200, revision_conflict=False, working=None, conflict_base=None):
    try:
        draft_page, drafts = _draft_list(request, draft)
    except OperationalError:
        # A failed list read is safe to retry only on an ordinary read-only route.
        if request.method != "GET" or set(request.GET) - {"draft", "revision", "quotes_page", "retry_list"}:
            raise
        retry = request.GET.copy()
        retry["retry_list"] = "1"
        return render(request, "enterprise_portal/owner_quote_drafts.html", {
            "draft_list_retry": retry.urlencode(),
        }, status=503)
    history = []
    if draft:
        history = list(draft.revisions.filter(owner=request.user).order_by("-revision"))
    form_values = initial if initial is not None else _initial(selected_revision.snapshot if selected_revision else None)
    unfinished = quote_working.available(request.user).order_by("-touched", "pk")
    reread = None
    if revision_conflict:
        reread = _quote_reread(history, conflict_base, draft.latest_revision, form_values)
    elif selected_revision and error == quote_working.CONFLICT:
        copy = next((item for item in unfinished if item.key == request.POST.get("request_key")
                     and item.draft_id == draft.pk and item.base_revision == draft.latest_revision), None)
        if copy:
            reread = _quote_reread(history, None, draft.latest_revision, form_values, copy)
    new_values = new_initial if new_initial is not None else _initial()
    erp_links = list(OwnerQuoteErpDraftLink.objects.filter(
        owner=request.user, revision=selected_revision,
    ).select_related("operation").order_by("created_at", "id")) if selected_revision else []
    today = timezone.localdate()
    date_status = quote_date_status(selected_revision.snapshot, today) if selected_revision else None
    missing_values = date_status == "current" and not has_handoff_values(selected_revision.snapshot)
    snapshot_mismatch = bool(selected_revision and
                             quote_snapshot_digest(selected_revision.snapshot) != selected_revision.payload_digest)
    can_start_order = can_view_business_workflows(request.user)
    sheet_notice = {} if can_start_order and not snapshot_mismatch else None
    copy_issue = _trade_copy_issue(request.user, selected_revision, history,
                                   sheet_notice=sheet_notice) if selected_revision else ""
    from .owner_quote_negotiation import available
    return render(request, "enterprise_portal/owner_quote_drafts.html", {
        "can_negotiate": bool(selected_revision and not copy_issue and not snapshot_mismatch and
                              available(selected_revision, _initial)),
        "drafts": drafts, "draft": draft, "history": history,
        "draft_page": draft_page,
        "list_reloaded": request.method == "GET" and request.GET.getlist("retry_list") == ["1"],
        "revision_conflict": revision_conflict,
        "working": working,
        "unfinished": unfinished,
        "quote_reread": reread,
        "selected_revision": selected_revision,
        # Saved prices must not follow an unsaved working copy or invalid revision form.
        "review_tiers": [dict(tier, cost_label=_review_cost(tier.get("unit_cost", "")))
                         for tier in selected_revision.snapshot.get("calculation", {}).get("tiers", [])]
                        if selected_revision else [],
        "can_start_order": can_start_order,
        "order_currency_issue": order_currency_issue(
            selected_revision.snapshot.get("quote_currency", "")) if selected_revision else "",
        "quote_date_status": date_status, "missing_quote_values": missing_values,
        "quote_snapshot_mismatch": snapshot_mismatch,
        "trade_copy_issue": copy_issue, "trade_sheet_notice": sheet_notice,
        "can_handoff": bool(draft and selected_revision and selected_revision.revision == draft.latest_revision
                            and date_status == "current" and not missing_values and not snapshot_mismatch),
        "initial": form_values,
        "new_initial": new_values,
        "source_token": source_token,
        "market_origin": market_origin,
        "inquiry_origin": inquiry_origin,
        "new_tier_rows": [{"number": i, "quantity": new_values.get(f"quantity_{i}", ""),
                            "cost": new_values.get(f"cost_{i}", ""), "margin": new_values.get(f"margin_{i}", "")}
                           for i in range(1, 6)],
        "tier_rows": [{"number": i, "quantity": form_values.get(f"quantity_{i}", ""),
                       "cost": form_values.get(f"cost_{i}", ""), "margin": form_values.get(f"margin_{i}", "")}
                      for i in range(1, 6)],
        "new_request_key": working.key if working and not working.draft_id else new_request_key or secrets.token_hex(16),
        "revision_request_key": working.key if working and working.draft_id else secrets.token_hex(16),
        "expected_revision": draft.latest_revision if draft else "",
        "erp_links": erp_links,
        "today": today.isoformat(),
        "error": error,
        "source_error": source_error,
    }, status=status)


@login_required
@require_http_methods(["GET", "POST"])
@csrf_protect
@never_cache
@trade_domains.phase_writes
def owner_quote_drafts(request):
    if not is_verified_enterprise_session(request):
        from django.contrib.auth.views import redirect_to_login
        return redirect_to_login(request.get_full_path())
    caps = capability_policy(request.user)
    if not is_enterprise_owner(request.user) or not caps["quotation_data"]:
        return HttpResponseForbidden("只有已验证的企业老板可以使用个人报价草稿。")
    if not trade_domains.for_owner(request.user.pk).sales:
        return trade_domains.unavailable(request)

    if "negotiation" in request.GET:
        from .owner_quote_negotiation import review
        return review(request, _initial)

    if request.method == "GET":
        if "resume" in request.GET:
            if set(request.GET) != {"resume"} or len(request.GET.getlist("resume")) != 1:
                raise Http404
            working = quote_working.read_copy(request.user, request.GET["resume"])
            if not working.draft_id:
                return _context(request, working=working, new_initial=working.fields)
            draft = working.draft
            if draft.owner_id != request.user.pk:
                raise Http404
            if working.base_revision != draft.latest_revision:
                return _context(request, draft=draft, initial=working.fields, revision_conflict=True,
                                conflict_base=working.base_revision)
            selected = get_object_or_404(draft.revisions, owner=request.user, revision=working.base_revision)
            return _context(request, draft=draft, selected_revision=selected, working=working, initial=working.fields)
        if "inquiry" in request.GET or "review" in request.GET:
            if (set(request.GET) != {"customer", "inquiry", "review"}
                    or any(len(request.GET.getlist(key)) != 1 for key in request.GET)
                    or len(request.GET["customer"]) != 32 or not re.fullmatch(r"[a-f0-9]{32}", request.GET["customer"])
                    or len(request.GET["inquiry"]) != 32 or not re.fullmatch(r"[a-f0-9]{32}", request.GET["inquiry"])
                    or not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                                        request.GET["review"])):
                from django.http import HttpResponseBadRequest
                return HttpResponseBadRequest("询盘来源参数无效，请返回客户资料页重新打开。")
            try:
                origin, prefill, _review = owner_inquiry_quote_seed(
                    request.user, request.GET["customer"], request.GET["inquiry"], request.GET["review"],
                )
            except CustomerEvidenceError as exc:
                return _context(request, error="询盘复核或工作簿来源已变化，请返回客户资料页重新确认。",
                                status=exc.status)
            initial = _initial()
            initial.update(prefill)
            token = signing.dumps(origin, salt=_INQUIRY_SOURCE_SALT, compress=True)
            return _context(request, new_initial=initial, source_token=token, inquiry_origin=origin,
                            new_request_key=secrets.token_hex(16))
        draft = selected = None
        draft_id = request.GET.get("draft", "")
        if draft_id:
            try:
                draft = get_object_or_404(BusinessQuoteDraft, id=draft_id, owner=request.user)
            except ValidationError:
                raise Http404 from None
            revision_raw = request.GET.get("revision", "")
            if revision_raw:
                if len(revision_raw) > 20 or not revision_raw.isascii() or not revision_raw.isdecimal() or int(revision_raw) < 1:
                    raise Http404
                selected = get_object_or_404(draft.revisions, revision=revision_raw, owner=request.user)
            else:
                selected = get_object_or_404(draft.revisions, revision=draft.latest_revision, owner=request.user)
        return _context(request, draft=draft, selected_revision=selected)

    action = request.POST.get("action", "")
    if action in {"keep_input", "discard_input"}:
        try:
            return quote_working.update_copy(request, _FIELDS)
        except OwnerQuoteError as exc:
            return _context(request, error=str(exc), status=exc.status)
    if action in {"erpnext_create_draft", "erpnext_reconcile"}:
        exact = ({"csrfmiddlewaretoken", "action", "revision_id", "quantity", "company_code",
                  "customer_code", "item_code", "mapping_confirmed"}
                 if action == "erpnext_create_draft" else {"csrfmiddlewaretoken", "action", "link_id"})
        if (request.GET or request.FILES or request.content_type != "application/x-www-form-urlencoded"
                or set(request.POST) != exact
                or any(len(request.POST.getlist(key)) != 1 for key in request.POST)):
            return _context(request, error="ERP 草稿表单内容无效，请刷新页面后重试。", status=400)
        if action == "erpnext_create_draft" and request.POST.get("mapping_confirmed") != "yes":
            return _context(request, error="请明确确认所填 ERP 公司、Customer 编号和 Item 编号。", status=400)
        try:
            if action == "erpnext_create_draft":
                result = create_or_reconcile_owner_quote_draft(
                    request.user, request.POST["revision_id"], request.POST["quantity"], {
                        "company_code": request.POST["company_code"],
                        "customer_code": request.POST["customer_code"],
                        "item_code": request.POST["item_code"],
                    },
                )
            else:
                result = reconcile_owner_quote_link(request.user, request.POST["link_id"])
        except OwnerQuoteErpError as exc:
            if exc.status == 403:
                return render(request, "enterprise_portal/owner_quote_drafts.html",
                              {"access_lost": True, "error": str(exc)}, status=403)
            return _context(request, error=str(exc), status=exc.status)
        except Exception:
            return _context(request, error="ERP 草稿结果未能确认；请查看现有操作记录并安全重试。", status=503)
        operation = result.operation
        revision = (OwnerQuoteErpDraftLink.objects.filter(owner=request.user, operation=operation)
                    .select_related("revision__draft").first())
        if revision:
            return redirect(f"{reverse('enterprise-owner-quote-drafts')}?draft={revision.revision.draft_id}&revision={revision.revision.revision}")
        return _context(request, error="ERP 草稿操作已记录，请重新打开报价版本查看状态。", status=202)

    allowed = {"csrfmiddlewaretoken", "action", "request_key", "source_token", "manual_basis_confirmed",
               "copy_version", "draft_id", "expected_revision", *_FIELDS}
    if (request.GET or request.FILES or request.content_type != "application/x-www-form-urlencoded"
            or not set(request.POST) <= allowed
            or any(len(request.POST.getlist(key)) != 1 for key in request.POST)):
        return _context(request, error="表单内容无效，请刷新页面后重试。", status=400)
    action = request.POST.get("action", "")
    required_common = {"csrfmiddlewaretoken", "action", "request_key", *_FIELDS}
    if "copy_version" in request.POST:
        if "source_token" in request.POST or not re.fullmatch(r"[0-9]{1,12}", request.POST["copy_version"]):
            return _context(request, error="暂存版本无效，请重新打开报价。", status=400)
        required_common.add("copy_version")
    exact = required_common if action == "create" else required_common | {"draft_id", "expected_revision"} if action == "revise" else set()
    accepted = ((exact, exact | {"source_token"}) if action == "create" else
                (exact, exact | {"manual_basis_confirmed"}) if action == "revise" else ())
    if not exact or set(request.POST) not in accepted:
        return _context(request, error="表单字段不完整或包含未识别内容，请刷新页面后重试。", status=400)
    payload = {key: request.POST.get(key, "") for key in _FIELDS}
    token = request.POST.get("source_token", "")
    origin = None
    try:
        if action == "create":
            if len(token) > 4096:
                raise OwnerQuoteError("市场来源表单无效，请重新选择来源。")
            if "source_token" not in request.POST:
                draft, revision, _ = quote_working.submit_manual(request.user, request.POST, payload)
            else:
                try:
                    signed_source = signing.loads(token, salt=_INQUIRY_SOURCE_SALT)
                except signing.BadSignature:
                    signed_source = None
                if isinstance(signed_source, dict) and signed_source.get("type") == "owner_customer_inquiry_review.v1":
                    from workbench.models import Customer
                    with transaction.atomic():
                        Customer.objects.select_for_update().filter(pk=signed_source.get("customer_id")).first()
                        origin = _inquiry_source_for_create(request.user, token, request.POST["request_key"])
                        draft, revision, _ = create_quote(
                            request.user, payload, request.POST["request_key"], origin=origin,
                        )
                else:
                    with transaction.atomic():
                        origin = _market_source_for_create(request.user, token, request.POST["request_key"])
                        draft, revision, _ = create_quote(
                            request.user, payload, request.POST["request_key"], origin=origin,
                        )
        else:
            draft, revision, _ = quote_working.submit_manual(request.user, request.POST, payload)
    except OwnerQuoteError as exc:
        draft = selected = None
        conflict = False
        if action == "revise":
            try:
                draft = BusinessQuoteDraft.objects.filter(id=request.POST["draft_id"], owner=request.user).first()
            except ValidationError:
                raise Http404 from None
            if draft:
                conflict = request.POST["expected_revision"] != str(draft.latest_revision)
                if not conflict:
                    selected = draft.revisions.filter(owner=request.user, revision=draft.latest_revision).first()
        inquiry_origin = origin if isinstance(origin, dict) and origin.get("type") == "owner_customer_inquiry_review.v1" else None
        market_origin = origin if isinstance(origin, dict) and origin.get("type") == "owner_market_trial_selected_prospect.v1" else None
        working = None
        if not conflict and "copy_version" in request.POST and str(exc) != quote_working.CONFLICT:
            working = quote_working.available(request.user).filter(
                key=request.POST["request_key"], draft=draft,
            ).first()
        return _context(request, draft=draft, selected_revision=selected, revision_conflict=conflict, working=working,
                        conflict_base=request.POST["expected_revision"] if conflict else None,
                        initial=payload, new_initial=payload if action == "create" else None,
                        source_token=token if origin is not None else "", market_origin=market_origin,
                        inquiry_origin=inquiry_origin,
                        source_error=(action == "create" and "source_token" in request.POST and origin is None),
                        new_request_key=request.POST.get("request_key") if action == "create" and origin is not None else None,
                        error=str(exc), status=exc.status)
    return redirect(f"{reverse('enterprise-owner-quote-drafts')}?draft={draft.pk}&revision={revision.revision}")


@login_required
@require_http_methods(["GET", "POST"])
@csrf_protect
@never_cache
@trade_domains.phase_writes
def owner_supplier_sourcing(request, sourcing_id=None):
    if not is_verified_enterprise_session(request):
        from django.contrib.auth.views import redirect_to_login
        return redirect_to_login(request.get_full_path())
    caps = capability_policy(request.user)
    if not is_enterprise_owner(request.user) or not caps["quotation_data"]:
        return HttpResponseForbidden("只有已验证的企业老板可以登记供应商询价与回复。")
    if not trade_domains.for_owner(request.user.pk).sales:
        return trade_domains.unavailable(request)

    source_token = ""
    source_origin = None
    prefill = {}
    selected = None
    if sourcing_id:
        selected = get_object_or_404(OwnerQuoteSourcing, pk=sourcing_id, owner=request.user)
    if request.method == "GET":
        if (not selected and set(request.GET) == {"sourcing_page"}
                and len(request.GET.getlist("sourcing_page")) == 1
                and re.fullmatch(r"[1-9][0-9]{0,8}", request.GET["sourcing_page"])):
            return _owner_supplier_sourcing_context(request, page_number=request.GET["sourcing_page"])
        if (selected and set(request.GET) == {"save_receipt"}
                and len(request.GET.getlist("save_receipt")) == 1
                and re.fullmatch(r"[a-f0-9]{32}", request.GET["save_receipt"])):
            return _owner_supplier_sourcing_context(
                request, selected=selected, reply_saved=consume_confirmation(request, key="supplier-reply"))
        if selected and set(request.GET) == {"history"} and request.GET.getlist("history") == ["1"]:
            from .supplier_history import history, reverse_history
            return render(request, "enterprise_portal/supplier_history.html", {
                **history(request.user, selected), **reverse_history(request.user, selected),
            })
        if not sourcing_id and set(request.GET)=={"design"} and len(request.GET.getlist("design"))==1:
            from .trade_contacts import seed_from_order
            prefill=seed_from_order(request.user,request.GET["design"])
        elif request.GET:
            if (set(request.GET) != {"customer", "inquiry", "review"}
                    or any(len(request.GET.getlist(key)) != 1 for key in request.GET)
                    or not re.fullmatch(r"[a-f0-9]{32}", request.GET.get("customer", ""))
                    or not re.fullmatch(r"[a-f0-9]{32}", request.GET.get("inquiry", ""))
                    or not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                                        request.GET.get("review", ""))):
                from django.http import HttpResponseBadRequest
                return HttpResponseBadRequest("询盘来源参数无效，请返回客户资料页重新打开。")
            try:
                source_origin, prefill, _review = owner_inquiry_quote_seed(
                    request.user, request.GET["customer"], request.GET["inquiry"], request.GET["review"],
                )
            except CustomerEvidenceError as exc:
                return render(request, "enterprise_portal/owner_supplier_sourcing.html", {
                    "error": "询盘复核或工作簿来源已变化，请返回客户资料页重新确认。",
                    "status": exc.status, "source_error": True,
                }, status=exc.status)
            source_token = signing.dumps(source_origin, salt=_INQUIRY_SOURCE_SALT, compress=True)
        return _owner_supplier_sourcing_context(request, selected=selected, source_token=source_token,
                                                source_origin=source_origin, prefill=prefill)

    action = request.POST.get("action", "")
    if request.GET or request.FILES or request.content_type != "application/x-www-form-urlencoded":
        return _owner_supplier_sourcing_context(request, selected=selected,
            error="表单内容无效，请刷新页面后重试。", status=400)
    if any(len(request.POST.getlist(key)) != 1 for key in request.POST if key != "applies_to"):
        return _owner_supplier_sourcing_context(request, selected=selected,
            error="表单字段重复，请刷新页面后重试。", status=400)
    from .supplier_conversion import ConversionForm, YIELD_FIELDS
    if action == "convert_units" and selected:
        form = ConversionForm(selected.requirements, request.POST)
        if set(request.POST) - {"csrfmiddlewaretoken", "action", *form.fields}:
            return _owner_supplier_sourcing_context(request, selected=selected, error="换算字段无效。", status=400)
        return _owner_supplier_sourcing_context(request, selected=selected, conversion=form,
                                                status=200 if form.is_valid() else 400)
    retry = None
    try:
        if action == "create_sourcing":
            allowed = {"csrfmiddlewaretoken", "action", "request_key", "source_token", "customer_label",
                       "item_label", "quote_unit", "specification", "mode",
                       *(f"quantity_{i}" for i in range(1, 6))}
            if set(request.POST) - {"csrfmiddlewaretoken", "source_token"} != allowed - {"csrfmiddlewaretoken", "source_token"}:
                raise OwnerQuoteError("询价表单字段无效，请刷新后重试。")
            if "source_token" in request.POST:
                token = request.POST["source_token"]
                if len(token) > 4096:
                    raise OwnerQuoteError("询盘来源表单无效，请从客户资料页重新打开。")
                try:
                    source_origin = signing.loads(token, salt=_INQUIRY_SOURCE_SALT)
                except signing.BadSignature:
                    raise OwnerQuoteError("询盘来源已失效，请从客户资料页重新打开。", status=409) from None
            prefill = {key: request.POST[key] for key in allowed - {"csrfmiddlewaretoken", "source_token", "action"}}
            sourcing, _created = create_sourcing(request.user, prefill, source=source_origin)
            return redirect("enterprise-owner-quote-sourcing-detail", sourcing_id=sourcing.pk)

        if action == "archive_reverse" and selected:
            from .supplier_estimates import ReverseForm
            form = ReverseForm(selected, request.POST)
            if set(request.POST) != {"csrfmiddlewaretoken", "action", *form.fields}:
                raise OwnerQuoteError("反推表单字段无效，请刷新后重试。")
            if not form.is_valid():
                return _owner_supplier_sourcing_context(request, selected=selected, reverse_form=form,
                                                         error="请核对反推记录。", status=400)
            form.archive(request.user)
            return redirect(request.path + "?history=1#reverse-archive")

        if action == "add_reply" and selected:
            allowed = {"csrfmiddlewaretoken", "action", "request_key", "supplier", "reference", "source",
                       "source_date", "valid_until", "unit", "currency", "unit_price", "min_quantity",
                       "moq_per_color", "tax_basis", "tax_rate", "freight", "sample_fee",
                       "sample_fee_included_in_quote", "sample_terms", "lead_time", "mode", "specification", "applies_to"}
            if set(request.POST) - {"csrfmiddlewaretoken", "applies_to", "sample_status", "delivery_status", "freight_basis", *YIELD_FIELDS} != allowed - {"csrfmiddlewaretoken", "applies_to"}:
                raise OwnerQuoteError("供应商回复表单字段无效，请刷新后重试。")
            retry = request.POST
            reply, _created = add_supplier_reply(request.user, selected.pk,
                {key: request.POST.get(key, "") for key in request.POST if key not in ("csrfmiddlewaretoken", "applies_to")},
                request.POST.getlist("applies_to"))
            return confirmed_redirect(request, request.path + "#supplier-comparison", key="supplier-reply")

        if action == "create_customer_quote" and selected:
            allowed = {"csrfmiddlewaretoken", "action", "request_key", "quote_currency", "valid_until",
                       "price_precision", *(f"quantity_{i}" for i in range(1, 6)),
                       *(f"margin_{i}" for i in range(1, 6)), *(f"reply_{i}" for i in range(1, 6))}
            if set(request.POST) - {"budget_yards_per_metre", "worksheet_yards_per_metre"} != allowed:
                raise OwnerQuoteError("报价表单字段无效，请刷新后重试。")
            retry = request.POST
            selections = {}
            for i in range(1, 6):
                qty = request.POST.get(f"quantity_{i}", "").strip()
                reply = request.POST.get(f"reply_{i}", "").strip()
                if qty:
                    selections[qty] = reply
            draft, revision, _created = create_customer_quote(request.user, selected.pk,
                {key: value for key, value in request.POST.items() if key != "csrfmiddlewaretoken"},
                selected_replies=selections)
            return redirect(f"{reverse('enterprise-owner-quote-drafts')}?draft={draft.pk}&revision={revision.revision}")
        raise OwnerQuoteError("操作无效，请从询价记录重新打开页面。")
    except OwnerQuoteError as exc:
        return _owner_supplier_sourcing_context(request, selected=selected,
            source_origin=source_origin, prefill=prefill, retry=retry, error=str(exc), status=exc.status)


def _can_retry_sourcing(owner, selected, data):
    """Never repopulate a used submission or a superseded inquiry as a new request."""
    from .models import OwnerSupplierReply
    if not re.fullmatch(r"[a-f0-9]{32}", data["request_key"]):
        return False
    if selected.origin.get("type") == "owner_customer_inquiry_review.v1":
        try:
            verify_owner_inquiry_quote_source(owner, selected.origin)
        except (CustomerEvidenceError, PermissionDenied):
            return False
    if data["action"] == "add_reply":
        return not OwnerSupplierReply.objects.filter(owner=owner, request_key=data["request_key"]).exists()
    return not BusinessQuoteDraft.objects.filter(owner=owner, create_request_key=data["request_key"]).exists()


def _owner_supplier_sourcing_context(request, *, selected=None, page_number=None, source_token="", source_origin=None,
                                    prefill=None, retry=None, error="", status=200, reply_saved=False, conversion=None, reverse_form=None):
    from .supplier_estimates import ReverseForm
    from .trade_contacts import picks
    if error and "source_token" in request.POST:
        # A retry must keep the original, still-current inquiry or require a fresh review.
        try:
            source_origin = verify_owner_inquiry_quote_source(request.user, source_origin)
        except (CustomerEvidenceError, PermissionDenied):
            return render(request, "enterprise_portal/owner_supplier_sourcing.html",
                          {"error": error, "source_error": True}, status=status)
        source_token = request.POST["source_token"]
    owned = OwnerQuoteSourcing.objects.filter(owner=request.user).only(
        "id", "created_at", "requirements"
    ).order_by("-created_at", "id")
    paginator = Paginator(owned, 50)
    # Opening an older request or saving a reply should keep its place in the list.
    if selected and paginator.num_pages > 1:
        preceding = owned.filter(
            Q(created_at__gt=selected.created_at) | Q(created_at=selected.created_at, pk__lt=selected.pk)
        ).count()
        page_number = preceding // paginator.per_page + 1
    records = paginator.get_page(page_number)
    replies = list(selected.replies.filter(owner=request.user)) if selected else []
    from .supplier_checks import offer_block
    from .owner_supplier_quotes import supplier_tier_cost
    from .supplier_conversion import ConversionForm, direct_preview
    for reply in replies:
        reply.exclusion = offer_block(reply.terms)
        if not reply.exclusion and "kg" in (selected.requirements["quote_unit"], reply.terms.get("unit")):
            try:
                reply.conversion = direct_preview(selected.requirements, reply.terms)
            except OwnerQuoteError as exc:
                reply.exclusion = str(exc)
        reply.eligible_quantities = []
        if not reply.exclusion:
            for qty in reply.terms["applies_to"]:
                try:
                    supplier_tier_cost(selected.requirements, reply.terms, qty)
                except OwnerQuoteError:
                    continue
                reply.eligible_quantities.append(qty)
            if not reply.eligible_quantities:
                reply.exclusion = "各数量档均不适用，请在到厂成本页核对起订量或样费。"
    requirements = selected.requirements if selected else {}
    requirements = requirements or {}
    quantities = requirements.get("quantities", [])
    available = {qty for reply in replies for qty in reply.eligible_quantities}
    reply_input = {"mode": requirements.get("mode"), "specification": requirements.get("specification", ""),
                   "source_date": timezone.localdate().isoformat(),
                   "applies_to": quantities if len(quantities) == 1 else []}
    quote_input = {"price_precision": "2"}
    quote_tiers = [{"quantity": qty} for qty in quantities]
    if retry and _can_retry_sourcing(request.user, selected, retry):
        if retry["action"] == "add_reply":
            reply_input = {k: v for k, v in retry.items() if k not in ("action", "csrfmiddlewaretoken")}
            reply_input["applies_to"] = retry.getlist("applies_to")
        else:
            quote_input = {k: retry.get(k, "") for k in (
                "request_key", "quote_currency", "valid_until", "price_precision", "budget_yards_per_metre",
                "worksheet_yards_per_metre")}
            # Keep positions from the saved inquiry. Never reassign a margin to a different quantity.
            for i, tier in enumerate(quote_tiers, 1):
                if retry[f"quantity_{i}"] != tier["quantity"]:
                    continue
                tier["margin"] = retry[f"margin_{i}"]
                for reply in replies:
                    if (str(reply.pk) == retry[f"reply_{i}"] and tier["quantity"] in reply.eligible_quantities
                            and reply.terms["currency"] == quote_input["quote_currency"]
                            and reply.terms["valid_until"] >= quote_input["valid_until"]):
                        tier["choice"] = reply.pk
                        break
    prefill = prefill or {}
    initial = {key: prefill.get(key, "") for key in ("customer_label", "item_label", "quote_unit")}
    tier_inputs = [prefill.get(f"quantity_{i}", "") for i in range(1, 6)]
    if not error:
        tier_inputs[0] = (prefill.get("qty") or tier_inputs[0]) if initial["quote_unit"] in ("m", "yd", "pc", "kg") else ""
    key = prefill.get("request_key", "")
    return render(request, "enterprise_portal/owner_supplier_sourcing.html", {
        "can_find": can_view_business_workflows(request.user),
        "suppliers": picks(request.user,"suppliers") if can_view_business_workflows(request.user) else [],
        "prefill": prefill, "tier_inputs": tier_inputs,
        "records": records, "selected": selected, "replies": replies, "requirements": requirements,
        "conversion": conversion or ConversionForm(requirements),
        "missing_reply_quantities": [qty for qty in quantities if qty not in available],
        "can_budget_yards": requirements.get("quote_unit") == "m" and any(
            r.eligible_quantities and r.terms.get("unit") == "yd" for r in replies
        ),
        "quantities": quantities, "initial": initial, "source_token": source_token,
        "source_origin": source_origin,
        "request_key": key if status == 400 and re.fullmatch(r"[a-f0-9]{32}", key) else secrets.token_hex(16),
        "reverse_form": (reverse_form or ReverseForm(selected)) if selected else None,
        "reply_saved": reply_saved,
        "reply_input": reply_input, "quote_input": quote_input, "quote_tiers": quote_tiers,
        "reply_request_key": reply_input.get("request_key") or secrets.token_hex(16),
        "quote_request_key": quote_input.get("request_key") or secrets.token_hex(16),
        "today": timezone.localdate().isoformat(), "error": error,
    }, status=status)
