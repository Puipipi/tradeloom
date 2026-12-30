"""Explicit, order-scoped workshop previews. Filed originals are never an image source."""
from io import BytesIO
from uuid import UUID

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from PIL import Image, ImageOps

from .models import TradeOrder, WorkshopSampleImage
from .policy import can_view_business_workflows
from .trade_logic import require, state


def _preview(upload):
    require(upload and 0 < upload.size <= 2 * 1024**2, "请选择不超过 2 MB 的车间专用样图。")
    try:
        with Image.open(upload, formats=("PNG", "JPEG")) as source:
            require(source.width * source.height <= 4_000_000 and max(source.size) <= 4096
                    and not getattr(source, "is_animated", False), "请使用不超过 400 万像素、长边不超过 4096 的静态图。")
            source.verify()
        upload.seek(0)
        with Image.open(upload, formats=("PNG", "JPEG")) as source:
            pixels = ImageOps.exif_transpose(source).convert("RGBA")
            pixels.thumbnail((768, 768), Image.Resampling.LANCZOS)
            # New pixels on white discard metadata, original container and hidden RGB behind transparency.
            clean = Image.new("RGB", pixels.size, "white")
            clean.paste(pixels, mask=pixels.getchannel("A"))
            output = BytesIO()
            clean.save(output, "JPEG", quality=82)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ValidationError("样图无法读取，请选择有效的 JPG 或 PNG。") from None
    require(output.tell() <= 512 * 1024, "样图缩小后仍过大，请降低分辨率后重试。")
    return output.getvalue()


def _seal(order, snapshot, item):
    proof = snapshot["proofs"].get(item)
    # approved includes latest design/decision and a later passing production review.
    if not snapshot["approved"] or snapshot["released"] or not proof or proof.actor_id != order.owner_id:
        return None
    # Fail closed on incomplete historical seals, even when the order-level review passed.
    fields = (proof.details.get(field) for field in ("version", "evidence", "location", "checkpoint"))
    if (snapshot["items"][item].pk < proof.pk and not proof.details.get("defect")
            and all(isinstance(value, str) and value.strip() for value in fields)):
        return proof


def image_context(order, snapshot, manage):
    images = {r.item: r for r in WorkshopSampleImage.objects.filter(order=order).defer("preview")}
    controls = {}
    for key, plan in snapshot["plans"].items():
        item = plan.details["item"]
        proof = _seal(order, snapshot, item)
        image = images.get(item)
        active = bool(proof and image and image.seal_id == proof.pk
                      and image.review_id == snapshot["groups"]["review"][-1].pk)
        if active:
            plan.workshop_image = image.pk
        if manage and (proof or image) and item not in controls:
            controls[item] = dict(item=item, plan=key, proof=proof, current=image.pk if image else "", active=active)
    return controls.values()


def read_image(request, order, snapshot, limited):
    query = request.GET
    if (request.method != "GET" or set(query) != {"order", "tab", "plan_id", "workshop_image"}
            or any(len(v) != 1 for _, v in query.lists())):
        raise PermissionDenied
    plan = snapshot["plans"].get(query["plan_id"])
    if not plan:
        raise Http404
    item = plan.details["item"]
    proof = _seal(order, snapshot, item)
    if not proof:
        raise Http404
    try:
        key = UUID(query["workshop_image"])
    except ValueError:
        raise Http404 from None
    # Recheck the assigned duty and order revision in the query returning bytes.
    images = WorkshopSampleImage.objects.filter(
        order=order, item=item, order__revision=order.revision, order__owner_id=order.owner_id,
        seal=proof, review=snapshot["groups"]["review"][-1])
    if limited:
        images = images.filter(order__assignments__member=request.user, order__assignments__duty="report")
    else:
        images = images.filter(order__owner=request.user)
    image = get_object_or_404(images.only("preview"), pk=key)
    return HttpResponse(bytes(image.preview), content_type="image/jpeg", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; default-src 'none'", "Cross-Origin-Resource-Policy": "same-origin",
    })


@transaction.atomic
def change_image(request, order, withdraw):
    post = request.POST
    if (not can_view_business_workflows(request.user) or set(request.GET) != {"order", "tab"}
            or any(len(v) != 1 for data in (request.GET, post, request.FILES) for _, v in data.lists())):
        raise PermissionDenied
    current = get_object_or_404(TradeOrder.objects.select_for_update(), owner=request.user, pk=order.pk)
    require(post.get("revision") == str(current.revision), "本单已更新，请刷新后重新核对样图。")
    snapshot = state(current)
    plan = snapshot["plans"].get(post.get("plan_id"))
    require(plan, "请核对本单工序。")
    item = plan.details["item"]
    old = WorkshopSampleImage.objects.filter(order=current, item=item).only("id").first()
    require(post.get("current") == (str(old.pk) if old else ""), "共享状态已变，请刷新后重新核对。")
    if withdraw:
        require(old and not request.FILES, "请核对要撤回的共享样图。")
        old.delete()
    else:
        proof = _seal(current, snapshot, item)
        require(proof and post.get("seal_id") == str(proof.pk), "请先核对本款当前封样及生产指令。")
        require(post.get("confirm_share") == "on", "请确认这张图可供本单生产日报人员查看。")
        require(set(request.FILES) == {"photo"}, "请只选择一张车间专用样图。")
        preview = _preview(request.FILES["photo"])
        if old:
            old.delete()
        WorkshopSampleImage.objects.create(order=current, item=item, seal=proof,
                                            review=snapshot["groups"]["review"][-1], preview=preview)
    current.revision += 1
    current.save(update_fields=["revision", "updated"])
    return redirect(f"{request.path}?order={order.pk}&tab=plan#workshop-images")
