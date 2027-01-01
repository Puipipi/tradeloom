"""Recovery for manual quotations. Never save source tokens or acknowledgements."""

from datetime import timedelta
import re

from django.contrib.auth import get_user_model
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone

from .models import BusinessQuoteDraft, BusinessQuoteRevision, QuoteWorkingCopy
from .owner_quotes import OwnerQuoteError, create_quote, revise_quote


MAX_COPIES = 20
KEY = re.compile(r"[0-9a-f]{32}")
CONFLICT = "暂存内容已变化，请重新打开核对。本页输入没有覆盖其他窗口。"


def available(owner):
    return QuoteWorkingCopy.objects.filter(owner=owner, touched__gt=timezone.now() - timedelta(days=7))


def read_copy(owner, number):
    if not re.fullmatch(r"[1-9][0-9]{0,17}", number):
        raise Http404
    return get_object_or_404(available(owner).select_related("draft"), pk=number)


def _locked(owner):
    # Serialize creation, discard and final submission even when the copy is absent.
    get_user_model().objects.select_for_update().only("pk").get(pk=owner.pk)
    copies = QuoteWorkingCopy.objects.filter(owner=owner)
    copies.filter(touched__lte=timezone.now() - timedelta(days=7)).delete()
    return copies


def _error(text=CONFLICT, status=409):
    return JsonResponse({"error": text}, status=status)


@transaction.atomic
def update_copy(request, fields):
    post, owner = request.POST, request.user
    discard = post["action"] == "discard_input"
    allowed = {"csrfmiddlewaretoken", "action", "request_key", "copy_version"}
    if not discard:
        allowed.update(fields)
        if "draft_id" in post:
            allowed.update({"draft_id", "expected_revision"})
    if (request.GET or request.FILES or request.content_type != "application/x-www-form-urlencoded"
            or set(post) != allowed or any(len(post.getlist(k)) != 1 for k in post)
            or not KEY.fullmatch(post["request_key"]) or not re.fullmatch(r"[0-9]{1,12}", post["copy_version"])):
        return _error("暂存参数无效，请重新打开报价。", 400)
    key, expected = post["request_key"], int(post["copy_version"])
    copies = _locked(owner)
    copy = copies.filter(key=key).first()
    if discard:
        if not copy or copy.version != expected:
            raise OwnerQuoteError("这份暂存已更新或失效，本次没有丢弃。请核对未完成报价列表。", status=409)
        copy.delete()
        return redirect("enterprise-owner-quote-drafts")
    values = {k: post[k] for k in fields}
    if any("\x00" in v or len(v) > (4000 if k == "basis_evidence" else 200) for k, v in values.items()):
        return _error("有字段过长或含无效字符，暂存失败。", 400)
    draft, base = None, 0
    if "draft_id" in post:
        if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", post["draft_id"]):
            raise Http404
        draft = get_object_or_404(BusinessQuoteDraft, owner=owner, pk=post["draft_id"])
        base = draft.latest_revision
        if post["expected_revision"] != str(base):
            return _error("报价已有新版本，请先核对最新报价。")
    if BusinessQuoteRevision.objects.filter(owner=owner, request_key=key).exists():
        return _error("该表单已保存为报价，请重新打开。")
    if copy:
        if copy.draft_id != (draft.pk if draft else None) or copy.base_revision != base:
            return _error()
        if copy.fields == values:
            return JsonResponse({"version": copy.version})
        if copy.version != expected:
            return _error()
        copy.fields = values
        copy.version += 1
        copy.save(update_fields=["fields", "version", "touched"])
    else:
        if expected:
            return _error()
        if copies.count() >= MAX_COPIES:
            return _error("已有 20 份未完成报价，请先整理暂存列表。")
        copy = QuoteWorkingCopy.objects.create(owner=owner, key=key, fields=values, draft=draft, base_revision=base)
    return JsonResponse({"version": copy.version})


@transaction.atomic
def submit_manual(owner, post, payload):
    key = post["request_key"]
    copy = _locked(owner).filter(key=key).first()
    if copy:
        if (post.get("draft_id", "") != (str(copy.draft_id) if copy.draft_id else "")
                or (post.get("copy_version") != str(copy.version) and copy.fields != payload)):
            raise OwnerQuoteError(CONFLICT, status=409)
    elif post.get("copy_version", "0") != "0" and not BusinessQuoteRevision.objects.filter(
        owner=owner, request_key=key,
    ).exists():
        raise OwnerQuoteError(CONFLICT, status=409)
    if post["action"] == "create":
        result = create_quote(owner, payload, key)
    else:
        result = revise_quote(owner, post["draft_id"], payload, post["expected_revision"], key,
                              manual_basis_confirmed=post.get("manual_basis_confirmed") == "yes")
    if copy:
        copy.delete()
    return result
