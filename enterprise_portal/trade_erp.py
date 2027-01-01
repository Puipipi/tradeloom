"""Opt-in order-scoped BOM handoff using ordinary trade steps and duties."""
from decimal import Decimal, localcontext
from hashlib import sha256
from io import BytesIO

from django import forms
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect

from .deadlines import OriginalFileField
from .models import OrderAttachment, TradeOrder, TradeStep
from .policy import can_view_business_workflows, trade_member
from .trade_forms import SECTIONS, step_form
from .trade_logic import require, state, validate


ACTIONS = {
    "erp_signal": "report", "erp_resolve": "report",
    "erp_bom": "assign", "erp_cancel": "assign", "erp_producer": "assign",
    "erp_pmc": "review", "erp_plan": "report", "erp_issue": "report", "erp_reconcile": "payment",
}
FLOOR_REASONS = ("缺料", "工期", "人员支援", "设备停机", "质量异常")


def last(s, kind):
    rows = s["groups"].get(kind, ())
    return rows[-1] if rows else None


def scalar(post, key, size=180):
    value = post.get(key, "").strip()
    require(value and len(value) <= size and "\x00" not in value, "请补齐资料，并核对字段长度。")
    return value


def components(raw):
    fields = SECTIONS["material"][1]
    result = {}
    for line in raw.splitlines():
        if not line.strip():
            continue
        parts = [x.strip() for x in line.split("|")]
        require(len(parts) in (4, 5), "每行请填写物料编码|名称规格|单位|单件用量，可在第五栏注明配置。")
        code, name, unit, usage = [fields[k].clean(v) for k, v in zip(("material", "name", "unit", "usage"), parts)]
        require(code.casefold() not in result and len(result) < 50, "每款最多 50 行，物料编码不可重复。")
        result[code.casefold()] = dict(material=code, name=name, unit=unit, usage=format(usage, "f"))
        if len(parts) == 5:
            result[code.casefold()]["category"] = fields["category"].clean(parts[4])
    require(result, "请先录入标准物料。")
    return list(result.values())


def component_text(row):
    parts = [row.get("master", row["material"]), row["name"], row["unit"], row["usage"]]
    if row.get("category"):
        parts.append(row["category"])
    return "|".join(parts)


def configured_materials(post, owner, boms, item):
    """Copy an owner's immutable revision. A common part is not a common receipt lot."""
    source_id = post.get("erp_source")
    prefix = post.get("lot_prefix", "").strip()
    require(len(prefix) <= 40 and not any(x in prefix for x in "|\n\r\x00"), "请核对物料批号前缀。")
    choices = {k for k in post if k.startswith("include_component_")}
    if source_id is not None:
        require("components" not in post and source_id.isascii() and source_id.isdecimal()
                and len(source_id) <= 18, "请选择一份可用的原配置。")
        source = TradeStep.objects.filter(order__owner=owner, kind="erp_bom", pk=source_id).first()
        require(source, "原配置不可用，请重新选择。")
        selected = []
        for i, c in enumerate(source.details["components"], 1):
            if c.get("category") == "选配件":
                key = f"include_component_{i}"
                if key not in choices:
                    continue
                require(post[key] == "on", "选配项有误，请重新选择。")
                choices.remove(key)
            selected.append(component_text(c))
        require(not choices, "选配项与原配置不符。")
        rows = components("\n".join(selected))
    else:
        require(not choices, "选配项缺少原配置。")
        rows = components(scalar(post, "components", 12000))
    masters, lots = {}, set()
    for code, bom in boms.items():
        if code == item:
            continue
        for c in bom.details["components"]:
            lots.add(c["material"].casefold())
            masters[c.get("master", c["material"]).casefold()] = c["name"], c["unit"]
    for row in rows:
        part = row["material"]
        if prefix:
            row["master"] = part
            row["material"] = SECTIONS["material"][1]["material"].clean(f"{prefix}-{part}")
        require(row["material"].casefold() not in lots, "跨款请使用不同物料批号。可填写本款专用的批号前缀。")
        previous = masters.get(part.casefold())
        require(not previous or previous == (row["name"], row["unit"]),
                "同一物料编码的名称规格和单位不一致，请核实或另设编码。")
    return rows


def shared_requirements(rows):
    groups = {}
    for style in rows:
        for line in style["rows"]:
            code = line.get("master", line["material"])
            key = code.casefold(), line["name"], line["unit"]
            group = groups.setdefault(key, dict(code=code, name=line["name"], unit=line["unit"],
                                                 styles=[], total=Decimal(0), pending=False))
            group["styles"].append(style["code"])
            if line["total"] is None:
                group["pending"] = True
            else:
                group["total"] += line["total"]
    return [g for g in groups.values() if len(g["styles"]) > 1]


def bill(s):
    return {r.details["item"]: r for r in s["groups"].get("erp_bom", ())}


def stamp(s):
    return [[code, row.pk, s["items"][code].pk if code in s["items"] else None] for code, row in bill(s).items()]


def current(s):
    row = last(s, "erp_pmc")
    if row and row.details["basis"] == stamp(s):
        return row


def cancelled(s):
    stop = last(s, "erp_cancel")
    return bool(stop and stop.pk > last(s, "erp_bom").pk)


def accepted(s):
    row = current(s)
    return row if row and row.details["decision"] == "核对通过" and not cancelled(s) else None


def production_file(upload):
    if not upload.name.lower().endswith(".xlsx"):
        return OriginalFileField().clean(upload)
    from xml.etree import ElementTree
    from workbench.intake.parser import _validate_archive
    from .trade_sheets import workbook_rows

    require(len(upload.name) <= 150, "文件名请控制在 150 字以内。")
    workbook_rows(upload)
    upload.seek(0)
    raw = upload.read()
    try:
        with _validate_archive(raw) as book:
            for name in book.namelist():
                require(not name.lower().endswith((".bin", ".xlsm")), "请使用不含宏或嵌入程序的普通工作簿。")
                if name.lower().endswith(".rels"):
                    require(not any(r.get("TargetMode", "").lower() == "external"
                                    for r in ElementTree.fromstring(book.read(name))),
                            "请先移除外部链接再提交生产单。")
    except (ElementTree.ParseError, ValueError, KeyError, LookupError):
        raise ValidationError("工作簿引用无效，请重新另存为普通 XLSX。") from None
    return upload.name, raw


def before_save(request, s, kind, data):
    """Called under the same order lock as ordinary /tasks/ and owner saves."""
    boms = bill(s)
    if not boms:
        if kind == "design" and ("production_sheet" in request.FILES or "production_confirm" in request.POST):
            raise ValidationError("未启用本单标准物料，请先联系负责人。")
        return
    if kind not in ("design", "review", "material", "stock", "plan", "report", "ship", "pack"):
        return
    require(not cancelled(s), "本单物料流程已撤销，须由负责人重新配置。")
    if kind in ("design", "review", "material", "stock", "plan"):
        require(len(request.GET.getlist("order")) == 1 and len(request.GET.getlist("tab")) <= 1
                and all(len(v) == 1 or (isinstance(SECTIONS[kind][1].get(k), forms.MultipleChoiceField)
                                         and len(set(v)) == len(v)) for k, v in request.POST.lists()), "单号、环节或提交字段重复，请核对。")
    if kind == "design":
        require(not s["materials"], "已有采购计划，请另开修订单，保留原生产依据。")
        require(data["item"] in boms, "请选择本单已配物料的款号。")
        require(request.POST.getlist("production_confirm") == ["on"]
                and set(request.FILES) == {"production_sheet"} and len(request.FILES.getlist("production_sheet")) == 1,
                "请上传一份生产单并确认可交给本单审核人员。")
        name, raw = production_file(request.FILES["production_sheet"])
        data.update(erp_bom=boms[data["item"]].pk, production_sha=sha256(raw).hexdigest(), production_name=name)
        return raw
    decision = accepted(s)
    require(decision, "请先提交当前生产单并通过 PMC 物料审核。")
    if kind == "material":
        match = next((c for c in boms[data["item"]].details["components"] if c["material"] == data["material"]), None)
        require(match and all(data[k] == match[k] for k in ("name", "unit"))
                and data["usage"] == Decimal(match["usage"]), "采购编码、规格、单位与单件用量须符合本款审核配置。")
        if match.get("category"):
            require(data["category"] == match["category"], "采购的配置类型与审核清单不符。")
        if match.get("master"):
            data["erp_master"] = match["master"]
        data["erp_pmc"] = decision.pk
    if kind == "review" and data["decision"] == "核对通过":
        for row in boms.values():
            for component in row.details["components"]:
                material = s["materials"].get(component["material"])
                require(material and material.details.get("erp_pmc") == decision.pk,
                        "当前审核版尚缺采购计划：" + component["material"])
        data["erp_pmc"] = decision.pk
    if kind == "stock" and data["movement"] == "生产领料":
        require(any(p.details["item"] == s["materials"][data["material"]].details["item"]
                    for p in s["plans"].values()), "请先安排本款工序。")
    if kind == "plan":
        supplies = [m for m in s["materials"].values() if m.details["item"] == data["item"]]
        require(not any(getattr(m, "stock_hold", False) for m in supplies), "请先核对本款供应商退货与库存。")
        require(all(getattr(m, "net_received", m.received) > 0 for m in supplies),
                "请先由仓管登记本款各物料合格到货。")


def sheet(request, order, tab, limited):
    query = request.GET
    key = query["erp_sheet"]
    if (request.method != "GET" or tab not in ("review", "design", "assign")
            or set(query) != {"order", "tab", "erp_sheet"} or any(len(v) != 1 for _, v in query.lists())
            or not key.isascii() or not key.isdecimal() or len(key) > 18):
        raise Http404
    rows = OrderAttachment.objects.select_related("step").filter(step__order=order, step__kind="design")
    if limited:
        rows = rows.filter(step__order__assignments__member=request.user, step__order__assignments__duty=tab)
        if tab == "design":
            rows = rows.filter(step__actor=request.user)
    else:
        rows = rows.filter(step__order__owner=request.user)
    row = get_object_or_404(rows, step_id=key)
    raw = bytes(row.content)
    d = row.step.details
    if d.get("production_sha") != sha256(raw).hexdigest():
        raise Http404
    response = FileResponse(BytesIO(raw), as_attachment=True, filename=d["production_name"],
                            content_type="application/octet-stream")
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


def production_role(order, s, user):
    row = max(filter(None, (last(s, "erp_producer"), last(s, "erp_bom"))), key=lambda r: r.pk)
    return bool(row and order.assignments.filter(pk=row.details["producer_id"], duty="report", member=user).exists())


def reconciliation(s):
    if (s["payment_issue"] or not s["contract"] or not s["approved"] or not accepted(s)
            or s["shipment"] not in ("已出运", "已交提单副本")):
        return
    payments = [r.pk for r in s["groups"]["payment"] if r.details["direction"] != "实际支出"]
    return dict(contract=last(s, "contract").pk, review=last(s, "review").pk, pmc=accepted(s).pk,
                shipment=next(r.pk for r in reversed(s["groups"]["ship"]) if r.details["stage"] == "已出运"),
                payments=payments, expected=str(s["contract"]["amount"]), paid=str(s["paid"]),
                balance=str(s["balance"]), result="已核销" if s["balance"] == 0 and payments else "差异待核对")


def production_form(kind, s, post=None):
    from .trade_views import choices_for
    form = step_form(kind, choices_for(s, kind), post)
    if kind == "stock":
        for key in tuple(form.fields):
            if key not in ("material", "movement", "day", "amount", "bad", "location", "note"):
                form.fields[key].widget = forms.HiddenInput()
        form.fields["movement"].choices = [("生产领料", "生产领料")]
        form.fields["bad"].widget = forms.HiddenInput()
    return form


@transaction.atomic
def record(request, order, tab, limited, action):
    post = request.POST
    if (ACTIONS.get(action) != tab or request.method != "POST" or request.FILES
            or request.GET.getlist("tab") not in ([], [tab]) or request.GET.getlist("order") != [str(order.pk)]
            or any(len(v) != 1 for _, v in post.lists())):
        raise PermissionDenied
    order = TradeOrder.objects.select_for_update().get(pk=order.pk)
    user = request.user
    if limited:
        if tab == "assign" or not trade_member(user) or not order.assignments.filter(member=user, duty=tab).exists():
            raise PermissionDenied
    elif user.pk != order.owner_id or not can_view_business_workflows(user):
        raise PermissionDenied
    require(post.get("revision") == str(order.revision), "本单已更新，请刷新后核对。")
    require(post.get("confirmed") == "on", "请确认本次记录。")
    s = state(order)
    boms = bill(s)
    groups = s["groups"]
    require(not s["released"] or action == "erp_resolve", "本单已放单，不能再修改。")
    if action not in ("erp_bom", "erp_signal", "erp_resolve"):
        require(boms and not cancelled(s), "未启用标准配置或已撤销。")
    if action in ("erp_bom", "erp_cancel"):
        require(not any(groups[k] for k in ("material", "stock", "plan", "pack", "ship"))
                and (boms or not s["items"]), "请在首款录入前启用，已有采购或生产记录不能改配或撤销。")
    if action in ("erp_signal", "erp_resolve"):
        fields = {"action", "revision", "confirmed", "note", "csrfmiddlewaretoken",
                  "reason" if action == "erp_signal" else "signal"}
        if set(post) - fields or "erp_ref" in request.GET:
            raise PermissionDenied
        pending = [row for row, answer in s["floor_signals"] if answer is None]
        data = dict(note=scalar(post, "note", 300))
        if action == "erp_signal":
            require(not cancelled(s) and s["shipment"] not in ("已出运", "已交提单副本"),
                    "生产已结束或协作已撤销，不能新增车间异常。")
            data["reason"] = forms.ChoiceField(choices=[(x, x) for x in FLOOR_REASONS]).clean(post.get("reason"))
            require(not any(row.actor_id == user.pk and row.details == data for row in pending), "已报过相同异常，请等待处理。")
        else:
            if limited:
                raise PermissionDenied
            original = next((r for r in pending if str(r.pk) == post.get("signal")), None)
            require(original, "未找到本单待处理的异常，请刷新后核对。")
            data["signal"] = original.pk
    elif action in ("erp_bom", "erp_producer"):
        assignment = order.assignments.select_related("member").filter(member__username=scalar(post, "producer", 150),
                                                                        duty="report").first()
        require(assignment and trade_member(assignment.member), "请先分配本单生产日报，再指定排产领料人员。")
        data = dict(producer_id=assignment.pk)
        if action == "erp_bom":
            item = scalar(post, "item", 120)
            rows = configured_materials(post, user, boms, item)
            if post.get("erp_source"):
                data["source_bom"] = int(post["erp_source"])
            require(item in boms or len(boms) < 50, "每单最多 50 款。")
            data.update(item=item, components=rows)
    elif action == "erp_cancel":
        data = dict(note=scalar(post, "note"))
    elif action == "erp_pmc":
        require(not groups["stock"] and not groups["plan"], "已经收货或排产，请另开修订单。")
        decision = forms.ChoiceField(choices=[(k, k) for k in ("退回修改", "核对通过")]).clean(post.get("decision"))
        require(not current(s), "本版已有结论，请业务修改后再审。")
        require(set(s["items"]) == set(boms), "请先由业务逐款提交生产单。")
        for code, row in s["items"].items():
            require(row.actor_id != user.pk and row.details.get("erp_bom") == boms[code].pk,
                    "须由其他人员提交当前配置的生产单。")
            raw = OrderAttachment.objects.filter(step=row).values_list("content", flat=True).first()
            require(raw and sha256(bytes(raw)).hexdigest() == row.details.get("production_sha"), "生产单缺失或不一致。")
        data = dict(decision=decision, note=scalar(post, "note"), basis=stamp(s))
    elif action == "erp_reconcile":
        basis = reconciliation(s)
        require(basis, "请先完成合同、生产核对及实际出运，并核实收款记录。")
        prior = last(s, action)
        require(not prior or prior.details["basis"] != basis, "此版已记录，请核对后续流水。")
        data = dict(basis=basis, note=scalar(post, "note"))
    else:
        if not limited or not production_role(order, s, user):
            raise PermissionDenied
        kind = "plan" if action == "erp_plan" else "stock"
        require(s["approved"], "请先核对生产指令。")
        form = production_form(kind, s, post)
        require(form.is_valid(), "请核对" + "、".join(form.fields[k].label for k in form.errors if k in form.fields))
        fields = form.cleaned_data
        if kind == "stock":
            require(fields["movement"] == "生产领料" and not fields["bad"], "只可按排单领料。")
            require(not any(fields[k] for k in fields if k not in (
                "material", "movement", "day", "amount", "bad", "location", "note")), "领料不接受其他收货或检验字段。")
        before_save(request, s, kind, fields)
        with localcontext() as context:
            context.prec = 64
            data = validate(order, fields, kind, s)
        action = kind
    row = TradeStep.objects.create(order=order, actor=user, kind=action, details=data)
    if action == "plan":
        from .trade_staff import check_plan
        try:
            check_plan(order, row, s)
        except ValidationError:
            raise ValidationError("排期与人员安排冲突，请联系负责人核查。") from None
    order.revision += 1
    order.save(update_fields=["revision", "updated"])
    if action in ("erp_signal", "erp_resolve"):
        from .trade_views import saved_redirect
        return saved_redirect(request, order, tab, "erp_recorded", "floor-signals")
    if "erp_return" in request.GET or "erp_ref" in request.GET:
        from .trade_views import saved_redirect
        return saved_redirect(request, order, tab, "erp_recorded", "erp")
    return redirect(f"{request.path}?order={order.pk}&tab={tab}#erp")


def panel(request, ctx, s):
    tab, limited, order = ctx["tab"], ctx["limited"], ctx["order"]
    boms = bill(s)
    if tab == "report":
        ctx["floor_signals"] = [(r, answer) for r, answer in reversed(s["floor_signals"])
                                if not limited or r.actor_id == request.user.pk]
        ctx["can_signal"] = not (s["released"] or cancelled(s) or s["shipment"] in ("已出运", "已交提单副本"))
        ctx["floor_reasons"] = FLOOR_REASONS
    if tab == "assign" and not limited:
        templates = TradeStep.objects.filter(order__owner=request.user, kind="erp_bom").order_by("-pk")
        ctx["erp_can_configure"] = not s["materials"] and (bool(boms) or not s["items"])
        authority = max(filter(None, (last(s, "erp_producer"), last(s, "erp_bom"))), key=lambda r: r.pk, default=None)
        if authority:
            ctx["erp_assignee"] = order.assignments.filter(pk=authority.details["producer_id"], duty="report").values_list(
                "member__username", flat=True).first()
        ctx["erp_producers"] = list(order.assignments.filter(duty="report").values_list("member__username", flat=True))
        ctx["erp_templates"] = templates.select_related("order")[:50]
        if "erp_template" in request.GET:
            if len(request.GET.getlist("erp_template")) != 1:
                raise Http404
            key = request.GET["erp_template"]
            if not key.isascii() or not key.isdecimal() or len(key) > 18:
                raise Http404
            source = get_object_or_404(templates, pk=key)
            ctx["erp_seed"] = source.details["item"]
            ctx["erp_lines"] = "\n".join(component_text(c) for c in source.details["components"])
            if request.GET.getlist("erp_manual") != ["1"]:
                ctx["erp_source"] = source
    if not boms or tab not in ("assign", "design", "review", "material", "stock", "report", "payment"):
        return
    ctx.update(erp_active=True, erp_cancelled=cancelled(s), erp_approved=bool(accepted(s)),
               erp_reviewed=s["approved"], erp_bought=bool(s["materials"]))
    if tab in ("payment", "assign"):
        basis = reconciliation(s)
        previous = last(s, "erp_reconcile")
        ctx.update(erp_balance=basis, erp_done=bool(previous and previous.details["basis"] == basis),
                   erp_history=reversed(s["groups"].get("erp_reconcile", [])))
    if tab == "payment":
        return
    if tab == "report":
        if limited and production_role(order, s, request.user) and s["approved"] and not ctx.get("production_closed"):
            ctx["erp_available"] = [(code, m.free, m.details["unit"]) for code, m in s["materials"].items()]
            for kind in ("plan", "stock"):
                form = production_form(kind, s)
                form.auto_id = "id_erp_" + kind + "_%s"
                ctx["erp_"+kind] = form
        return
    if tab == "stock":
        return
    if tab == "design" and ctx.get("form") and "item" in ctx["form"].fields:
        ctx["form"].fields["item"] = forms.ChoiceField(label="标准款号", choices=[("", "请选择")] + [(x,x) for x in boms])
    if tab in ("design", "review", "assign"):
        ctx["erp_verdict"] = current(s)
        ctx["erp_decisions"] = reversed(s["groups"].get("erp_pmc", ()))
    ctx["erp_rows"] = []
    for code, bom in boms.items():
        design = s["items"].get(code)
        valid = design and design.details.get("erp_bom") == bom.pk
        link = valid and (tab in ("review", "assign") or (tab == "design" and (not limited or design.actor_id == request.user.pk)))
        qty = design.details["qty"] if valid else None
        rows = [{**c, "total": Decimal(c["usage"])*int(qty) if qty else None} for c in bom.details["components"]]
        ctx["erp_rows"].append(dict(code=code, bom=bom.pk, qty=qty, sheet=design.pk if link else None, rows=rows))
        if (tab == "material" and not ctx["form"].is_bound and ctx["erp_approved"]
                and request.GET.getlist("erp_line") and request.GET.getlist("erp_pmc") == [str(accepted(s).pk)]):
            for c in rows:
                if request.GET.getlist("erp_line") == [c["material"]]:
                    # Do not carry an unrelated price or supplier from a previous default.
                    ctx["form"].initial = {k: c[k] for k in ("material", "name", "unit", "usage")}
                    if c.get("category"):
                        ctx["form"].initial["category"] = c["category"]
                    ctx["form"].initial["item"] = code
                    ctx.pop("material_seed", None)
    if tab == "material" and ctx["erp_approved"]:
        ctx["erp_pmc_id"] = accepted(s).pk
    if tab in ("assign", "review", "material"):
        ctx["erp_shared"] = shared_requirements(ctx["erp_rows"])
