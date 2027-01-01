"""Bound, read-mostly workflow tools. Only an explicitly approved public search advances its own queue."""
import hashlib
import re
from urllib.parse import urlencode

from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse

from workbench.models import OwnerSku, ProspectSearch
from workbench.prospecting import keywords, service
from workbench.prospecting.views import has_available_continuation
from workbench.sku import duty_reference

from . import catalog_images, customer_inquiry_speech, prospect_batch, prospect_channels, trade_logic
from .customer_inquiry_intake import _extract, _normalize, _plain_email
from .models import OwnerCustomerProfile, TradeOrder
from .workflow_tool_plan import LABELS, PlanError


def _single(query):
    matches = list(query[:2])
    if not matches:
        raise PlanError("未找到当前账号可用的完整匹配。请核对标识及记录状态。")
    if len(matches) > 1:
        raise PlanError("存在多个匹配。请在原页面核对身份，潜客搜索可改用完整搜索标识。")
    return matches[0]


def bind(owner, steps):
    """Resolve before review and again before running. Never join customer, style or order by inference."""
    objects, sources = {}, {}
    for step in steps:
        name, key = step["tool"], step.get("key")
        if name == "order":
            order = objects[name] = _single(TradeOrder.objects.filter(owner=owner, number=key))
            sources[name] = f"业务单 {key} · {order.pk} · 第 {order.revision} 版"
        elif name == "customer":
            profile = objects[name] = _single(OwnerCustomerProfile.objects.select_related("customer").filter(
                owner=owner, archived=False, customer__merged_into__isnull=True, customer__display_name=key))
            sources[name] = f"客户 {key} · {profile.customer_id} · 档案 {profile.pk} 第 {profile.revision} 版"
        elif name == "sku":
            sku = objects[name] = _single(OwnerSku.objects.filter(owner=owner, sku=key, active=True))
            sources[name] = f"SKU {key} · {sku.pk} · {sku.updated_at.isoformat()}"
        elif name == "tariff":
            snapshot = objects[name] = objects["sku"].cost_entries.order_by("-created_at", "-id").first()
            if not snapshot or not snapshot.hs_code:
                raise PlanError("在用 SKU 的最新成本快照没有 HS 编码，无法查询。")
            try:
                code = duty_reference.normalize_code(snapshot.hs_code)
            except duty_reference.DutyReferenceError as exc:
                raise PlanError(str(exc)) from None
            if step["market"] == "EU" and step["origin"] != "CN":
                raise PlanError("现有欧盟适配器仅支持明确的 CN 原产地。未替换原产地。")
            authority, _ = duty_reference.source_info(step["market"], code)
            sources[name] = (f"{authority} · {step['market']} {step.get('origin', '')} · HS {code} · "
                             f"快照 {snapshot.pk} · {snapshot.created_at.isoformat()}")
        elif name == "search":
            searches = ProspectSearch.objects.filter(
                owner_key=str(owner.pk), mode__in=("retailer", "intermediary"),
            ).exclude(criteria__startswith=prospect_channels.PREFIX)
            field = "criteria" if re.fullmatch("[0-9a-f]{64}", key) else "product"
            search = objects[name] = _single(searches.filter(**{field: key}))
            sources[name] = (f"潜客搜索 {search.product} · {search.market} · {search.criteria} · "
                             f"{search.updated.isoformat()}")
        elif name == "crawl":
            search = objects["search"]
            if not has_available_continuation(search):
                raise PlanError("该搜索没有可用的下一批，请回潜客搜索核对。")
            sources[name] = sources["search"] + f" · 当前队列 {len(search.frontier)} 项，一批最多 {service.BATCH} 步"
        elif name == "chart":
            sources[name] = sources["order"]
        elif name == "mail":
            sources[name] = sources["customer"] + " · " + sources["sku"]
        elif name == "voice":
            sources[name] = sources["customer"]
        elif name == "images":
            sources[name] = sources["sku"]
    return objects, sources


def _attachment(upload):
    digest = hashlib.sha256()
    for chunk in upload.chunks():
        digest.update(chunk)
    upload.seek(0)
    return "SHA-256 " + digest.hexdigest()


def _advance(owner, search, check_access):
    with transaction.atomic():
        locked = ProspectSearch.objects.select_for_update().filter(
            pk=search.pk, owner_key=str(owner.pk), updated=search.updated, criteria=search.criteria).first()
        if not locked or not has_available_continuation(locked):
            raise PlanError("搜索已变动，请重新核对。")
        batch = service.advance(locked.pk, owner=owner)
        check_access()  # Revoke during the batch rolls back the local search writes.
        result = batch.receipt
        counts = (f"新读 {result['fetched']} 页，缓存 {result['cached']} 页，"
                  f"评估 {result['assessed']} 家，错误 {len(result['errors'])} 项。")
        return {
            "summary": counts + ("请到搜索记录核对未读原因。" if result["errors"] else str(result["next"])[:200]),
            "source": f"搜索 {search.criteria} · 批次 {batch.pk}",
            "warning": bool(result["errors"] or not (result["fetched"] or result["cached"])),
            "url": _discovery(search),
        }


def _discovery(search):
    return reverse("enterprise-prospect-discovery") + "?" + urlencode({"search": search.criteria})


def _tariff(snapshot, step):
    try:
        data = duty_reference.lookup(code=snapshot.hs_code, market=step["market"], origin=step.get("origin", ""))
    except duty_reference.DutyReferenceError as exc:
        raise PlanError(str(exc)) from None
    base = duty_reference.unique_plain_base(data)
    summary = ("未得到唯一的普通基础税率。" if base is None else f"一般基础参考 {base}%。")
    return {"summary": summary + " ".join(data["warnings"]), "url": data["source_url"],
            "details": [f"{data['source']} · {data['as_of']}"] +
                       [f"{row['label']} · {str(row['raw'])[:120]}" for row in data["candidates"][:8]],
            "warning": base is None}


def execute_step(owner, step, objects, uploads, previews, check_access):
    """Keep full text, thumbnails and raw speech out of the persistent summary."""
    name = step["tool"]
    if name == "order":
        order = objects[name]
        state = trade_logic.state(order)
        objects["counts"] = {"款式": len(state["items"]), "物料": len(state["materials"]),
                             "排产步骤": len(state["plans"]), "已装箱款式": len(state["packs"])}
        return {"summary": f"{state['phase']} · {state['shipment']} · 单据交期 {order.due}",
                "url": reverse("enterprise-trade-operations") + "?" + urlencode({"order": order.pk})}
    if name == "chart":
        counts = objects["counts"]
        return {"summary": "按同一版本统计各类记录数。各项口径不同，不表示完成率。",
                "bars": [{"label": key, "value": value, "scale": max(1, *counts.values())}
                         for key, value in counts.items()]}
    if name == "sku":
        sku = objects[name]
        return {"summary": " · ".join(v for v in (sku.sku, sku.name, sku.size, sku.material) if v),
                "url": reverse("enterprise-workbench-products") + "?" + urlencode({"owner_sku_q": sku.sku})}
    if name == "tariff":
        return _tariff(objects[name], step)
    if name == "customer":
        profile = objects[name]
        return {"summary": f"{profile.get_status_display()} · {profile.get_grade_display() or '未定级'}",
                "url": reverse("enterprise-workbench-customer-detail", args=[profile.customer_id])}
    if name == "search":
        search = objects[name]
        # An exact public category can be carried into the existing, separately consented search page.
        region = next((k for k, v in prospect_batch.REGIONS.items() if v == search.market), None)
        if region and search.product in prospect_batch.PRODUCTS and not search.market_trial_id:
            previews["batch"] = dict(product=search.product, market=search.market, mode=search.mode, region=region)
        suggestions = keywords.suggestions(search.product, search.market, search.mode)
        return {"summary": f"已存 {search.companies.count()} 家，{search.passes.count()} 批。以下为检索词建议，未发起付费搜索。",
                "details": [row["phrase"] for row in suggestions[:6]], "url": _discovery(search)}
    if name == "crawl":
        return _advance(owner, objects["search"], check_access)
    if name == "mail":
        upload = uploads[name]
        try:
            text, _ = _normalize(_plain_email(upload), "mail", objects["sku"].sku)
            groups = _extract(text, objects["sku"].sku, "mail")
        except ValidationError as exc:
            raise PlanError(exc.messages[0]) from None
        previews["mail"] = groups
        return {"summary": "买方需求摘录待核对，未写入客户档案。", "details": [_attachment(upload)] +
                [f"{group['name']} · 行 " + "、".join(str(q["line"]) for q in group["quotes"])
                 for group in groups if group["quotes"]]}
    if name == "voice":
        upload = uploads[name]
        data, error, _ = customer_inquiry_speech.transcribe(upload)
        if error:
            raise PlanError(error)
        previews["voice"] = data["draft"]
        return {"summary": f"本机转写 {len(data['windows'])} 段。说话人未标注，需人工核对。",
                "details": [_attachment(upload), *data["windows"]]}
    if name == "images":
        files = uploads.getlist(name)
        options = catalog_images.Options(dict(action="preview", format="jpg", edge=1200, sharpness=100,
                                              brightness=100, color=100, columns=2))
        if not options.is_valid():
            raise PlanError("图片预览设置不可用。")
        processed, _ = catalog_images.process(files, options.cleaned_data, [])
        if not any(row.get("src") for row in processed["rows"]):
            raise PlanError(" ".join(row["error"] for row in processed["rows"]))
        previews["images"] = processed["rows"]
        details = []
        for index, row in enumerate(processed["rows"], 1):
            details.append(row.get("error") or
                           f"第 {index} 张 · {row['width']} × {row['height']} · {_attachment(files[index - 1])}")
        return {"summary": "本机批量预览，未替换原图。" if processed["ok"] else "部分图片无法处理，请逐项核对。",
                "details": details, "warning": not processed["ok"]}
    raise PlanError("未知工具。")
