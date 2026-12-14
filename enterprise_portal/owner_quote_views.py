from __future__ import annotations

import secrets
import re

from django.contrib.auth.decorators import login_required
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import transaction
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
from .models import BusinessQuoteDraft, OwnerCustomerEvidenceReview, OwnerMarketTrial
from .customer_evidence import (
    CustomerEvidenceError, owner_inquiry_quote_seed, verify_owner_inquiry_quote_source,
)
from .owner_quotes import OwnerQuoteError, create_quote, quote_snapshot_digest, revise_quote
from .owner_quote_erp import (
    OwnerQuoteErpError,
    create_or_reconcile_owner_quote_draft,
    reconcile_owner_quote_link,
)
from workbench.models import OwnerQuoteErpDraftLink
from workbench.models import ProspectCompany, ProspectSearch
from .policy import capability_policy, is_enterprise_owner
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
def owner_quote_market_start(request, trial_id):
    if not is_verified_enterprise_session(request):
        from django.contrib.auth.views import redirect_to_login
        return redirect_to_login(request.get_full_path())
    caps = capability_policy(request.user)
    if not is_enterprise_owner(request.user) or not caps["quotation_data"]:
        return HttpResponseForbidden("只有已验证的企业老板可以使用个人报价草稿。")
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
    if not snapshot:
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
        result[f"cost_{i}"] = tier.get("unit_cost", "")
        result[f"margin_{i}"] = tier.get("target_margin_percent", "")
    return result


def _context(request, *, draft=None, selected_revision=None, initial=None, new_initial=None,
             source_token="", market_origin=None, inquiry_origin=None, source_error=False,
             new_request_key=None, error="", status=200):
    drafts = list(BusinessQuoteDraft.objects.filter(owner=request.user).order_by("-updated_at", "id")[:50])
    from django.db.models import F
    from .models import BusinessQuoteRevision
    names = {r.draft_id: (r.snapshot.get("customer_label",""),r.snapshot.get("item_label",""))
             for r in BusinessQuoteRevision.objects.filter(owner=request.user,draft__in=drafts,
                                                          revision=F("draft__latest_revision"))}
    for item in drafts:
        item.display_customer, item.display_product = names.get(item.pk,("", ""))
    history = []
    if draft:
        history = list(draft.revisions.filter(owner=request.user).order_by("-revision"))
    form_values = initial if initial is not None else _initial(selected_revision.snapshot if selected_revision else None)
    new_values = new_initial if new_initial is not None else _initial()
    erp_links = list(OwnerQuoteErpDraftLink.objects.filter(
        owner=request.user, revision=selected_revision,
    ).select_related("operation").order_by("created_at", "id")) if selected_revision else []
    return render(request, "enterprise_portal/owner_quote_drafts.html", {
        "drafts": drafts, "draft": draft, "history": history,
        "selected_revision": selected_revision,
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
        "new_request_key": new_request_key or secrets.token_hex(16), "revision_request_key": secrets.token_hex(16),
        "expected_revision": draft.latest_revision if draft else "",
        "erp_links": erp_links,
        "today": timezone.localdate().isoformat(),
        "error": error,
        "source_error": source_error,
    }, status=status)


@login_required
@require_http_methods(["GET", "POST"])
@csrf_protect
@never_cache
def owner_quote_drafts(request):
    if not is_verified_enterprise_session(request):
        from django.contrib.auth.views import redirect_to_login
        return redirect_to_login(request.get_full_path())
    caps = capability_policy(request.user)
    if not is_enterprise_owner(request.user) or not caps["quotation_data"]:
        return HttpResponseForbidden("只有已验证的企业老板可以使用个人报价草稿。")

    if request.method == "GET":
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
            draft = get_object_or_404(BusinessQuoteDraft, id=draft_id, owner=request.user)
            revision_raw = request.GET.get("revision", "")
            if revision_raw:
                if len(revision_raw) > 20 or not revision_raw.isascii() or not revision_raw.isdecimal() or int(revision_raw) < 1:
                    from django.http import Http404
                    raise Http404
                selected = get_object_or_404(draft.revisions, revision=revision_raw, owner=request.user)
            else:
                selected = get_object_or_404(draft.revisions, revision=draft.latest_revision, owner=request.user)
        return _context(request, draft=draft, selected_revision=selected)

    action = request.POST.get("action", "")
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
            return _context(request, error=str(exc), status=exc.status)
        except Exception:
            return _context(request, error="ERP 草稿结果未能确认；请查看现有操作记录并安全重试。", status=503)
        operation = result.operation
        revision = (OwnerQuoteErpDraftLink.objects.filter(owner=request.user, operation=operation)
                    .select_related("revision__draft").first())
        if revision:
            return redirect(f"{reverse('enterprise-owner-quote-drafts')}?draft={revision.revision.draft_id}&revision={revision.revision.revision}")
        return _context(request, error="ERP 草稿操作已记录，请重新打开报价版本查看状态。", status=202)

    allowed = {"csrfmiddlewaretoken", "action", "request_key", "source_token", "manual_basis_confirmed", "customer_label", "item_label", "quote_unit",
                "quote_currency", "quote_date", "valid_until", "basis_evidence", "basis_date", "basis_valid_until",
                "basis_currency", "price_precision", *(f"{field}_{i}" for i in range(1, 6)
                   for field in ("quantity", "cost", "margin")), "draft_id", "expected_revision"}
    if (request.GET or request.FILES or request.content_type != "application/x-www-form-urlencoded"
            or not set(request.POST) <= allowed
            or any(len(request.POST.getlist(key)) != 1 for key in request.POST)):
        return _context(request, error="表单内容无效，请刷新页面后重试。", status=400)
    action = request.POST.get("action", "")
    required_common = {"csrfmiddlewaretoken", "action", "request_key", *_FIELDS}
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
                draft, revision, _ = create_quote(request.user, payload, request.POST["request_key"])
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
            draft, revision, _ = revise_quote(request.user, request.POST["draft_id"], payload,
                                               request.POST["expected_revision"], request.POST["request_key"],
                                               manual_basis_confirmed=request.POST.get("manual_basis_confirmed") == "yes")
    except OwnerQuoteError as exc:
        draft = None
        if action == "revise":
            draft = BusinessQuoteDraft.objects.filter(id=request.POST.get("draft_id"), owner=request.user).first()
        inquiry_origin = origin if isinstance(origin, dict) and origin.get("type") == "owner_customer_inquiry_review.v1" else None
        market_origin = origin if isinstance(origin, dict) and origin.get("type") == "owner_market_trial_selected_prospect.v1" else None
        return _context(request, draft=draft, initial=payload, new_initial=payload if action == "create" else None,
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
def owner_supplier_sourcing(request, sourcing_id=None):
    if not is_verified_enterprise_session(request):
        from django.contrib.auth.views import redirect_to_login
        return redirect_to_login(request.get_full_path())
    caps = capability_policy(request.user)
    if not is_enterprise_owner(request.user) or not caps["quotation_data"]:
        return HttpResponseForbidden("只有已验证的企业老板可以登记供应商询价与回复。")

    source_token = ""
    source_origin = None
    prefill = {}
    selected = None
    if sourcing_id:
        selected = get_object_or_404(OwnerQuoteSourcing, pk=sourcing_id, owner=request.user)
    if request.method == "GET":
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
    try:
        if action == "create_sourcing":
            allowed = {"csrfmiddlewaretoken", "action", "request_key", "source_token", "customer_label",
                       "item_label", "quote_unit", "specification", "mode",
                       *(f"quantity_{i}" for i in range(1, 6))}
            if set(request.POST) - {"csrfmiddlewaretoken", "source_token"} != allowed - {"csrfmiddlewaretoken", "source_token"}:
                raise OwnerQuoteError("询价表单字段无效，请刷新后重试。")
            token = request.POST.get("source_token", "")
            source = None
            if token:
                if len(token) > 4096:
                    raise OwnerQuoteError("询盘来源表单无效，请从客户资料页重新打开。")
                try:
                    source = signing.loads(token, salt=_INQUIRY_SOURCE_SALT)
                except signing.BadSignature:
                    raise OwnerQuoteError("询盘来源已失效，请从客户资料页重新打开。", status=409) from None
            sourcing, _created = create_sourcing(request.user,
                {key: request.POST.get(key, "") for key in request.POST if key != "csrfmiddlewaretoken"},
                source=source)
            return redirect("enterprise-owner-quote-sourcing-detail", sourcing_id=sourcing.pk)

        if action == "add_reply" and selected:
            allowed = {"csrfmiddlewaretoken", "action", "request_key", "supplier", "reference", "source",
                       "source_date", "valid_until", "unit", "currency", "unit_price", "min_quantity",
                       "moq_per_color", "tax_basis", "tax_rate", "freight", "sample_fee",
                       "sample_fee_included_in_quote", "sample_terms", "lead_time", "mode", "specification", "applies_to"}
            if set(request.POST) - {"csrfmiddlewaretoken", "applies_to"} != allowed - {"csrfmiddlewaretoken", "applies_to"}:
                raise OwnerQuoteError("供应商回复表单字段无效，请刷新后重试。")
            reply, _created = add_supplier_reply(request.user, selected.pk,
                {key: request.POST.get(key, "") for key in request.POST if key not in ("csrfmiddlewaretoken", "applies_to")},
                request.POST.getlist("applies_to"))
            return redirect("enterprise-owner-quote-sourcing-detail", sourcing_id=selected.pk)

        if action == "create_customer_quote" and selected:
            allowed = {"csrfmiddlewaretoken", "action", "request_key", "quote_currency", "valid_until",
                       "price_precision", *(f"quantity_{i}" for i in range(1, 6)),
                       *(f"margin_{i}" for i in range(1, 6)), *(f"reply_{i}" for i in range(1, 6))}
            if set(request.POST) != allowed:
                raise OwnerQuoteError("报价表单字段无效，请刷新后重试。")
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
        return _owner_supplier_sourcing_context(request, selected=selected, source_token=request.POST.get("source_token", ""),
            error=str(exc), status=exc.status)


def _owner_supplier_sourcing_context(request, *, selected=None, source_token="", source_origin=None,
                                    prefill=None, error="", status=200):
    from .trade_contacts import picks
    from .policy import can_view_business_workflows
    records = list(OwnerQuoteSourcing.objects.filter(owner=request.user).order_by("-created_at", "id")[:50])
    replies = list(selected.replies.filter(owner=request.user)) if selected else []
    requirements = selected.requirements if selected else {}
    requirements = requirements or {}
    quantities = requirements.get("quantities", [])
    initial = {"customer_label": (prefill or {}).get("customer_label", ""),
               "item_label": (prefill or {}).get("item_label", ""),
               "quote_unit": (prefill or {}).get("quote_unit", "")}
    return render(request, "enterprise_portal/owner_supplier_sourcing.html", {
        "can_find": can_view_business_workflows(request.user),
        "suppliers": picks(request.user,"suppliers") if can_view_business_workflows(request.user) else [],
        "prefill": prefill,
        "records": records, "selected": selected, "replies": replies, "requirements": requirements,
        "quantities": quantities, "initial": initial, "source_token": source_token,
        "source_origin": source_origin, "request_key": secrets.token_hex(16),
        "reply_request_key": secrets.token_hex(16), "quote_request_key": secrets.token_hex(16),
        "today": timezone.localdate().isoformat(), "error": error,
    }, status=status)
