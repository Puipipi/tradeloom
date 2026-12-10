from __future__ import annotations

import secrets

from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods

from .email_login import is_verified_enterprise_session
from .models import BusinessQuoteDraft
from .owner_quotes import OwnerQuoteError, create_quote, revise_quote
from .owner_quote_erp import (
    OwnerQuoteErpError,
    create_or_reconcile_owner_quote_draft,
    reconcile_owner_quote_link,
)
from workbench.models import OwnerQuoteErpDraftLink
from .policy import capability_policy, is_enterprise_owner

_FIELDS = {
    "customer_label", "item_label", "quote_unit", "quote_currency", "quote_date", "valid_until",
    "basis_evidence", "basis_date", "basis_valid_until", "basis_currency", "price_precision",
    *(f"{field}_{i}" for i in range(1, 6) for field in ("quantity", "cost", "margin")),
}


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


def _context(request, *, draft=None, selected_revision=None, initial=None, error="", status=200):
    drafts = list(BusinessQuoteDraft.objects.filter(owner=request.user).order_by("-updated_at", "id")[:50])
    history = []
    if draft:
        history = list(draft.revisions.filter(owner=request.user).order_by("-revision"))
    form_values = initial if initial is not None else _initial(selected_revision.snapshot if selected_revision else None)
    new_values = _initial()
    erp_links = list(OwnerQuoteErpDraftLink.objects.filter(
        owner=request.user, revision=selected_revision,
    ).select_related("operation").order_by("created_at", "id")) if selected_revision else []
    return render(request, "enterprise_portal/owner_quote_drafts.html", {
        "drafts": drafts, "draft": draft, "history": history,
        "selected_revision": selected_revision,
        "initial": form_values,
        "new_initial": new_values,
        "new_tier_rows": [{"number": i, "quantity": "", "cost": "", "margin": ""} for i in range(1, 6)],
        "tier_rows": [{"number": i, "quantity": form_values.get(f"quantity_{i}", ""),
                       "cost": form_values.get(f"cost_{i}", ""), "margin": form_values.get(f"margin_{i}", "")}
                      for i in range(1, 6)],
        "new_request_key": secrets.token_hex(16), "revision_request_key": secrets.token_hex(16),
        "expected_revision": draft.latest_revision if draft else "",
        "erp_links": erp_links,
        "today": timezone.localdate().isoformat(),
        "error": error,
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

    allowed = {"csrfmiddlewaretoken", "action", "request_key", "customer_label", "item_label", "quote_unit",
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
    if not exact or set(request.POST) != exact:
        return _context(request, error="表单字段不完整或包含未识别内容，请刷新页面后重试。", status=400)
    payload = {key: request.POST.get(key, "") for key in _FIELDS}
    try:
        if action == "create":
            draft, revision, _ = create_quote(request.user, payload, request.POST["request_key"])
        else:
            draft, revision, _ = revise_quote(request.user, request.POST["draft_id"], payload,
                                               request.POST["expected_revision"], request.POST["request_key"])
    except OwnerQuoteError as exc:
        draft = None
        if action == "revise":
            draft = BusinessQuoteDraft.objects.filter(id=request.POST.get("draft_id"), owner=request.user).first()
        return _context(request, draft=draft, initial=payload, error=str(exc), status=exc.status)
    return redirect(f"{reverse('enterprise-owner-quote-drafts')}?draft={draft.pk}&revision={revision.revision}")
