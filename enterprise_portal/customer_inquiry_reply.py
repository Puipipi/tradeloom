"""One private reply per reviewed customer inquiry. No mail or delivery side effects."""
from hashlib import sha256
from io import BytesIO
import json
import re
from uuid import uuid4

from django import forms
from django.core.exceptions import PermissionDenied
from django.core.signing import Signer
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.http import content_disposition_header
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods
from PIL import Image

from workbench.models import OwnerSku
from .customer_inquiry_intake import reply_key
from .customer_insights import CUSTOMER_ID
from .customer_operations import _fresh_post_caps, _lock_customer_identity
from .customer_outreach import paused, pending_stops, waiting_until
from .models import InquiryReply, OwnerCustomerProfile


# Pillow verifies the PNG data chunks but does not read the final IEND checksum.
PNG_END = bytes.fromhex("00000000 49454e44 ae426082")


class DraftForm(forms.Form):
    body = forms.CharField(label="回复正文", required=False, max_length=4000,
                           widget=forms.Textarea(attrs={"rows": 5}))
    image = forms.FileField(label="选择或替换原图", required=False,
                            widget=forms.FileInput(attrs={"accept": "image/png,image/jpeg"}))

    def clean_body(self):
        return self.cleaned_data["body"].replace("\r\n", "\n").replace("\r", "\n")

    def clean_image(self):
        upload = self.cleaned_data["image"]
        if not upload:
            return None
        name = upload.name
        fmt = {"png": "PNG", "jpg": "JPEG", "jpeg": "JPEG"}.get(name.rpartition(".")[2].lower())
        if (not fmt or "." not in name or len(name) > 160 or
                re.search(r'[\x00-\x1f\x7f\\/:*?"<>|\u202a-\u202e\u2066-\u2069]', name)):
            raise forms.ValidationError("请选择文件名清晰的 PNG 或 JPEG 原图。")
        if not 0 < upload.size <= 2 * 1024 * 1024:
            raise forms.ValidationError("原图须在 2 MB 以内。")
        data = upload.read()
        try:
            if len(data) != upload.size or (fmt == "PNG" and not data.endswith(PNG_END)):
                raise ValueError
            with Image.open(BytesIO(data), formats=(fmt,)) as image:
                if image.width * image.height > 16_000_000 or max(image.size) > 10000 or getattr(image, "is_animated", False):
                    raise forms.ValidationError("仅限静态图片，最多 1600 万像素，长边不超过 10000 像素。")
                image.verify()
            with Image.open(BytesIO(data), formats=(fmt,)) as image:
                image.load()
        except (Image.DecompressionBombError, ValueError, SyntaxError, OSError, OverflowError, TypeError,
                IndexError, KeyError, RuntimeError):
            raise forms.ValidationError("原图不完整或格式不符，请重新选择。")
        return name, data


def _authorize(request):
    caps = _fresh_post_caps(request, "owner_tools")
    if not all(caps[key] for key in ("customer_alias_data", "customer_insights", "batch_detail")):
        raise PermissionDenied


def _ticket(profile, reply):
    # Remain stable across an identical submission retry, never across a draft edit or profile change.
    state = [reply.source_key, profile.revision, profile.customer.display_name, reply.revision,
             reply.body, reply.filename, reply.size, reply.sha256]
    return Signer(salt="inquiry-reply.v1").signature(json.dumps(state))


def _original(request, reply, data):
    etag = f'"{reply.sha256}"'
    start, end = 0, len(data) - 1
    partial = request.headers.get("Range")
    ranged = partial and request.headers.get("If-Range", etag) == etag
    if ranged:
        match = re.fullmatch(r"bytes=([0-9]{1,12})-([0-9]{0,12})", partial)
        if match:
            start = int(match[1])
            end = min(end, int(match[2] or end))
        if not match or start > end:
            return HttpResponse(status=416, headers={"Content-Range": f"bytes */{len(data)}"})
    response = HttpResponse(data[start:end + 1], content_type="application/octet-stream")
    if ranged:
        response.status_code = 206
        response["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
    response["Accept-Ranges"] = "bytes"
    response["ETag"] = etag
    response["Content-Length"] = end - start + 1
    response["Content-Disposition"] = content_disposition_header(True, reply.filename)
    response["X-Content-Type-Options"] = "nosniff"
    return response


def _parse(request):
    post = request.POST
    action = post.get("action")
    if (request.GET or action not in ("save", "remove", "submit", "handoff")
            or any(len(post.getlist(key)) != 1 for key in post)):
        return None, None
    common = {"csrfmiddlewaretoken", "action", "ticket", "confirmed"}
    if action == "handoff":
        if request.FILES or post.keys() - common - {"reference", "message"}:
            return None, None
        return action, None
    if (post.keys() - common - {"body"} or "body" not in post or request.FILES.keys() - {"image"}
            or len(request.FILES.getlist("image")) > 1 or (request.FILES and action != "save")):
        return None, None
    return action, DraftForm(post, request.FILES)


@never_cache
@require_http_methods(["GET", "POST"])
@csrf_protect
def inquiry_reply(request, customer_id, source):
    _authorize(request)
    if not CUSTOMER_ID.fullmatch(customer_id) or not re.fullmatch("[0-9a-f]{64}", source):
        raise Http404
    action, form, valid = None, None, True
    if request.method == "POST":
        action, form = _parse(request)
        if not action:
            return HttpResponse("请从询盘草稿页重新操作，每次仅可保存一张图片。", status=400)
        # Decode before taking customer locks.
        valid = form is None or form.is_valid()
    elif request.GET:
        if set(request.GET) != {"original"} or len(request.GET.getlist("original")) != 1:
            raise Http404
        action = "original"

    with transaction.atomic():
        profiles = OwnerCustomerProfile.objects.select_related("customer")
        skus = OwnerSku.objects.all()
        if action:
            _lock_customer_identity()
            profiles = profiles.select_for_update()
            skus = skus.select_for_update()
        profile = get_object_or_404(profiles, owner_id=request.user.pk, customer_id=customer_id,
                                    customer__merged_into__isnull=True)
        records = [r for r in profile.details.get("inquiries", []) if reply_key(profile, r) == source]
        if len(records) != 1:
            raise Http404
        record = records[0]
        if (paused(profile) or waiting_until(profile) or pending_stops(request.user, customer_id, profile)
                or not skus.filter(owner_id=profile.owner_id, pk=record["sku_id"], sku=record["sku"],
                                   active=True).exists()):
            return HttpResponse("当前联系设置或商品状态不允许交接，请返回客户档案核对。", status=409)
        if action:
            _authorize(request)
        # The profile lock serializes first creation as well as edits, submission and handoff.
        reply = InquiryReply.objects.defer("content").filter(profile=profile, source_key=source).first()
        if not reply:
            reply = InquiryReply(profile=profile, source_key=source)
        ticket = _ticket(profile, reply)

        def page(error="", status=200):
            return render(request, "workbench/enterprise_inquiry_reply.html", {
                "profile": profile, "record": record, "reply": reply, "ticket": ticket,
                "form": form if form is not None else DraftForm(initial={"body": reply.body}),
                "error": error,
            }, status=status)

        if not action:
            return page()
        if action == "original":
            if not reply.message_id or request.GET["original"] != str(reply.message_id):
                raise Http404
        elif not constant_time_compare(request.POST.get("ticket", ""), ticket):
            return HttpResponse("客户、询盘或草稿已变化，请返回原询盘刷新核对。", status=409)
        if not valid:
            return page("未能保存修改，已存原图保持不变。", 400)
        if action in ("save", "remove"):
            if reply.message_id:
                return page("已提交的交接内容不可覆盖。", 409)
            image = form.cleaned_data["image"]
            if action == "remove":
                if not reply.sha256:
                    return page("当前草稿没有可移除的原图。", 409)
                reply.filename, reply.content, reply.sha256, reply.size = "", b"", "", 0
            elif image:
                reply.filename, reply.content = image
                reply.sha256, reply.size = sha256(reply.content).hexdigest(), len(reply.content)
            reply.body = form.cleaned_data["body"]
            reply.revision += 1
            reply.save()
        else:
            data = bytes(reply.content)
            if not data or len(data) != reply.size or sha256(data).hexdigest() != reply.sha256:
                return page("原图缺失或摘要不符，无法交接。请核对原件。", 409)
            if action == "original":
                return _original(request, reply, data)
            if request.POST.get("confirmed") != "yes":
                return page("请先核对客户、正文和原图，并勾选确认。", 400)
            if action == "submit":
                if not reply.body or form.cleaned_data["body"] != reply.body:
                    return page("请先保存完整正文，再核对并提交。", 409)
                if not reply.message_id:
                    reply.message_id, reply.submitted_at = uuid4(), timezone.now()
                    reply.save(update_fields=["message_id", "submitted_at"])
            elif action == "handoff":
                reference = request.POST.get("reference", "").strip()
                if not reply.message_id or request.POST.get("message") != str(reply.message_id):
                    return page("请核对本地消息号后重新登记。", 409)
                if not reference or len(reference) > 180 or "\x00" in reference:
                    return page("请核对已提交的消息并填写实际交接凭据编号。", 400)
                if reply.handed_off_at and reply.handoff_reference != reference:
                    return page("已登记的交接凭据不可覆盖。", 409)
                if not reply.handed_off_at:
                    reply.handoff_reference, reply.handed_off_at = reference, timezone.now()
                    reply.save(update_fields=["handoff_reference", "handed_off_at"])
    return redirect("enterprise-inquiry-reply", customer_id=customer_id, source=source)
