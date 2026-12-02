import copy
import re
from uuid import uuid4

from django.db import transaction
from django.utils import timezone

from workbench.customers.inquiries import selected_lines
from workbench.customers.service import customer_family_ids, resolve_customer
from workbench.models import CustomerInquiryAssessment
from .models import Quotation, QuoteRevision
from .pricing import MODES, UNITS, QuoteError, normalized_reply, pricing, quantities, unit, word


def inferred_quantities(text):
    numeral = r"(?:\d+(?:\.\d+)?|[零一二两三四五六七八九十百千万]+)"
    groups = re.compile(rf"({numeral}(?:\s*[、和及与]\s*{numeral})*)\s*(码|米|件)")
    pairs = []
    for match in groups.finditer(text):
        before = text[max(0,match.start()-8):match.start()]
        after = text[match.end():match.end()+3]
        if re.search(r"(?:门幅|幅宽|宽度?|长度?|每卷|单价|起订量?|上批|上次)\s*$",before) or after.startswith(("宽","长","起订","/","／")):
            continue
        pairs.extend((n,match[2]) for n in re.findall(numeral,match[1]))
    digits = dict(zip("零一二三四五六七八九", range(10)), 两=2)
    def number(raw):
        if raw[0].isdigit():
            return raw
        value = group = digit = 0
        for char in raw:
            if char in digits:
                digit = digits[char]
            elif char == "万":
                value += (group + digit or 1) * 10000
                group = digit = 0
            else:
                group += (digit or 1) * {"十":10,"百":100,"千":1000}[char]
                digit = 0
        return str(value + group + digit)
    return [(number(raw), u) for raw,u in pairs]


def fields(data, prior=None):
    prior = prior or {}
    result = dict(prior)
    text = word(data.get("inquiry", prior.get("inquiry")), "买方询盘原文", 6000)
    result["inquiry"] = text
    inferred = inferred_quantities(text)
    inferred_unit = next((k for k,v in UNITS.items() if inferred and {u for _,u in inferred} == {v}), None)
    result["unit"] = unit(data.get("unit") or prior.get("unit") or inferred_unit)
    result["quantities"] = quantities(data.get("quantities") or prior.get("quantities") or
                                       [n for n,u in inferred if u == UNITS[result["unit"]]])
    product = re.search(r"双面缎带|单面缎带|罗纹带|雪纱带|天鹅绒带|缎带|丝带|织带|蝴蝶结",text)
    def single_positive(pattern):
        hits = []
        for match in re.finditer(pattern,text,re.I):
            before = re.split(r"[，。；、,;]", text[max(0,match.start()-14):match.start()])[-1]
            if not re.search(r"不是|不要|排除|不用|非|包装盒|礼盒宽| carton",before):
                hits.append(match[0])
        return hits[0] if len(set(hits)) == 1 else ""
    width = single_positive(r"(?:\d+(?:\.\d+)?)\s*(?:毫米|厘米|mm|cm)")
    color = single_positive(r"(?:酒红|深红|浅红|红|蓝|绿|金|银|黑|白|粉|紫|橙|黄)色")
    use = re.search(r"(?:用于|用作)([^，。！？,？]{2,40})|([^，。！？,？]{2,40})用(?:[，。！？,？]|$)",text)
    candidates = {"specification":width + color,
                  "use":next((v for v in use.groups() if v), "") if use else ""}
    result["product"] = word(data.get("product") or prior.get("product") or (product[0] if product else ""), "品名", 200)
    for key, label in [("specification","规格"), ("color_code","色号"), ("use","用途")]:
        result[key] = word(data.get(key,prior.get(key)) if prior else data.get(key) or candidates.get(key), label, 500, False)
    if not prior:
        result["extracted_candidates"] = {**candidates,"product":product[0] if product else ""}
        result["specification_reviewed"] = bool(data.get("specification") and data.get("product"))
    elif data.get("specification") and (data.get("product") or prior.get("product")):
        result["specification_reviewed"] = True
    result["mode"] = data.get("mode", prior.get("mode", "undecided"))
    if not isinstance(result["mode"],str) or result["mode"] not in MODES:
        raise QuoteError("请选择现货、染色或待确认。")
    return result


def rfq(state):
    needs = []
    if not state.get("specification_reviewed") or not state["specification"]:
        needs.append("请确认产品规格及颜色。")
    if state["mode"] == "undecided":
        needs.append("请确认按现货色或按指定色号染色，亦可向供应商分别询价。")
    if state["mode"] != "stock" and not state["color_code"]:
        needs.append("如需染色，请提供色号或实物色样编号。")
    amounts = "、".join(state["quantities"]) + UNITS[state["unit"]]
    draft = (f"请报{state['product']}（{state['specification'] or '规格待确认'}），"
             f"{MODES[state['mode']]}，色号 {state['color_code'] or '待确认'}，数量档 {amounts}。"
             "请分档注明币种、计价单位、单色起订量、适用数量、打样费用与条件、税费口径、每档总运费及交期。")
    priced = state.get("pricing") or {}
    remaining = sorted(set(state["quantities"]) - {t["quantity"] for t in priced.get("tiers",[])},key=float)
    return {"questions":needs, "supplier_rfq":draft if remaining else "", "pending_quantities":remaining}


@transaction.atomic
def create(actor, data):
    customer = resolve_customer(word(data.get("customer_id"), "客户编号"))
    data = dict(data)
    assessment_id = data.get("inquiry_id")
    source = {}
    if assessment_id:
        row = CustomerInquiryAssessment.objects.filter(pk=word(assessment_id,"询盘编号"),customer_id__in=customer_family_ids(customer)).first()
        if not row:
            raise QuoteError("当前客户没有这一询盘。",404)
        later = CustomerInquiryAssessment.objects.filter(customer_id__in=customer_family_ids(customer),inquiry_key=row.inquiry_key)
        if any(r.data["action"]["kind"] == "stop_quote" and r.data["selection"]["end"] >= row.data["selection"]["end"] for r in later):
            raise QuoteError("该询盘已停止报价。",409)
        lines = selected_lines(customer.pk,row.source_id,row.data["selection"])
        data["inquiry"] = "\n".join(line["text"] for line in lines if line["role"] == "buyer")
        source = {"inquiry_id":row.pk,"source_id":row.source_id,"selection":row.data["selection"]}
    state = fields(data)
    state.update(source=source, replies=[], pricing=None, confirmed=False)
    if any(data.get(k) for k in ("market_trial_id","market_sku","market_candidate_id")):
        from workbench.market_assistant.service import quote_context
        try:
            context = quote_context(actor,word(data.get("market_trial_id"),"试销编号"),
                                    word(data.get("market_sku"),"试销 SKU"),data.get("market_candidate_id") or None)
        except ValueError as exc:
            raise QuoteError(str(exc)) from None
        state.update(context)
        state["market_context"] = dict(context)
    quote = Quotation.objects.create(owner=actor, customer=customer)
    return QuoteRevision.objects.create(quote=quote, number=1, action="inquiry",reason="收到买方询盘",actor=actor,snapshot=state)


def latest(actor, quote_id, *, lock=False):
    qs = Quotation.objects.filter(pk=quote_id, owner=actor)
    quote = (qs.select_for_update() if lock else qs).first()
    if not quote:
        raise QuoteError("报价不存在。",404)
    return quote.revisions.order_by("-number").first()


def public_data(rev):
    state = rev.snapshot
    return {"quote_id":rev.quote_id,"revision":rev.number,"customer_id":rev.quote.customer_id,
            "action":rev.action,"reason":rev.reason,**state,**rfq(state)}


def customer_draft(revision):
    s = revision.snapshot
    price = s["pricing"]
    if price:
        from .pricing import check_basis_validity
        for tier in price["tiers"]:
            check_basis_validity(tier,price["valid_until"])
    if not price or {t["quantity"] for t in price["tiers"]} != set(s["quantities"]):
        raise QuoteError("报价条件尚未核实。",409)
    return {"quote_id":revision.quote_id,"revision":revision.number,"customer_id":revision.quote.customer_id,
            "customer":revision.quote.customer.display_name, "product":s["product"],"specification":s["specification"],
            "mode":s["mode"],"color_code":s["color_code"],"unit":s["unit"],"currency":price["currency"],
            "valid_until":price["valid_until"],"confirmed":s["confirmed"],
            "tiers":[{k:r[k] for k in ("quantity","unit_price","total","sample_extra","lead_time","sample_terms","tax_terms","freight_terms")} for r in price["tiers"]]}


@transaction.atomic
def change(actor, quote_id, data):
    old = latest(actor,quote_id,lock=True)
    if type(data.get("expected_revision")) is not int or data["expected_revision"] != old.number:
        raise QuoteError("报价版本已变化，请刷新后再提交。",409)
    reason = word(data.get("reason"),"操作原因",800)
    action = data.get("action")
    state = copy.deepcopy(old.snapshot)
    if state.get("abandon_reference"):
        raise QuoteError("该报价已关闭，请另建报价。",409)
    if state.get("order_event_id"):
        raise QuoteError("已关联实际订单，请另建报价。",409)
    if action in ("revise","reply","price"):
        for key in ("sent_reference","buyer_confirmation_reference"):
            state.pop(key,None)
    if action == "revise":
        if "inquiry" in data:
            raise QuoteError("原始询盘不可改写。")
        state = fields(data,state)
        changed_specs = any(state[k] != old.snapshot[k] for k in ("product","specification","color_code","mode","unit"))
        if changed_specs:
            state.update(replies=[],pricing=None)
        elif state["quantities"] != old.snapshot["quantities"]:
            for reply in state["replies"]:
                if not reply["applies_to"]:
                    reply["applies_to"] = list(old.snapshot["quantities"])
            if state["pricing"]:
                state["pricing"]["tiers"] = [t for t in state["pricing"]["tiers"] if t["quantity"] in state["quantities"]]
        state["confirmed"] = False
    elif action == "reply":
        reply = normalized_reply(data.get("reply"),state["unit"])
        reply["id"] = uuid4().hex
        state["replies"].append(reply)
        state["confirmed"] = False
    elif action == "price":
        state.update(pricing=pricing(state,data),confirmed=False)
    elif action == "confirm":
        draft = customer_draft(old)
        if draft["confirmed"] or draft["valid_until"] < timezone.localdate().isoformat():
            raise QuoteError("该报价已确认或有效期已过。",409)
        state["confirmed"] = True
    elif action == "sent":
        customer_draft(old)
        if not state["confirmed"] or state["pricing"]["valid_until"] < timezone.localdate().isoformat() or state.get("sent_reference"):
            raise QuoteError("请核对当前已批准报价的有效期和发送记录。",409)
        state["sent_reference"] = word(data.get("sent_reference"),"实际发送凭据",500)
    elif action == "buyer_confirm":
        if not state.get("sent_reference") or state.get("buyer_confirmation_reference"):
            raise QuoteError("请核对已发送报价及客户确认记录。",409)
        state["buyer_confirmation_reference"] = word(data.get("buyer_confirmation_reference"),"买方确认凭据",500)
    elif action == "abandon":
        state["abandon_reference"] = word(data.get("abandon_reference"),"关闭报价的事实依据",500)
    elif action == "sample":
        state["sample_reference"] = word(data.get("sample_reference"),"实际打样凭据",500)
    elif action == "order":
        if not state["confirmed"]:
            raise QuoteError("请先确认报价。",409)
        from .order_links import link_order
        state["order_link"] = link_order(old,data)
        state["order_event_id"] = state["order_link"]["event_id"]
    else:
        raise QuoteError("未知报价操作。")
    return QuoteRevision.objects.create(quote=old.quote,number=old.number+1,action=action,actor=actor,reason=reason,snapshot=state)
