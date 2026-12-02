"""Match a confirmed quotation tier to a specific line in immutable customer order evidence."""
from workbench.customers.service import customer_family_ids, resolve_customer
from workbench.models import Customer, CustomerEvent
from .models import QuoteRevision
from .pricing import QuoteError, decimal, word


def _typed_value(fields, key):
    entries = fields.get(key, [])
    if isinstance(entries, list) and len(entries) == 1 and isinstance(entries[0], dict):
        entry = entries[0]
        if entry.get("state") == "present":
            return entry.get("value")


def link_order(rev, data):
    state = rev.snapshot
    canonical = resolve_customer(rev.quote.customer)
    Customer.objects.select_for_update().get(pk=canonical.pk)
    family = customer_family_ids(canonical)
    event = CustomerEvent.objects.filter(pk=word(data.get("order_event_id"),"订单证据编号"),
                customer_id__in=family,event_type=CustomerEvent.Kind.ORDER).select_related("source_candidate").first()
    if not event:
        raise QuoteError("没有找到与当前客户匹配的实际订单证据。")
    document = word(data.get("order_document_reference"),"订单单号",140)
    archive = event.source_candidate.typed_payload
    fields = archive.get("fields",{})
    if _typed_value(fields,"document_reference") != document:
        raise QuoteError("订单单号与归档凭据不符。")
    qty = decimal(data.get("order_quantity"),"成交档位",positive=True)
    if qty not in {decimal(q,"报价数量") for q in state["quantities"]}:
        raise QuoteError("订单数量与报价档位不符。")
    price = state["pricing"]
    sku = state.get("market_sku") or (price.get("sku_evidence") or {}).get("sku") or price["approved_rule"].get("erp",{}).get("item_code")
    evidence = {"document_reference":document,"event_id":event.pk,"source_candidate_id":event.source_candidate_id,
                "sku":sku or "", "product":state["product"],"unit":state["unit"],"quantity":str(qty)}
    lines = archive.get("lines",event.payload.get("lines"))
    if lines is None and any(k in fields for k in ("sku","item_code","product")):
        lines = [{k:_typed_value(fields,k) for k in ("sku","item_code","product","unit","quantity","quote_id")}]
        lines[0]["line_id"] = "1"
    if lines is not None:
        line_id = word(data.get("order_line_id"),"归档订单行号",140)
        if not isinstance(lines,list):
            raise QuoteError("订单行证据格式无效。")
        matching = [line for line in lines if isinstance(line,dict) and str(line.get("line_id","")) == line_id]
        if len(matching) != 1:
            raise QuoteError("未找到唯一的归档订单行。")
        line = matching[0]
        code = line.get("sku") or line.get("item_code")
        if ((code and (not sku or code != sku)) or (not code and line.get("product") != state["product"])
                or line.get("quote_id") not in (None,"",rev.quote_id)
                or line.get("unit") != state["unit"] or decimal(line.get("quantity"),"订单行数量") != qty):
            raise QuoteError("订单行的商品、报价编号、数量或单位不匹配。")
        evidence["line_id"] = line_id
        evidence["match"] = "source_line"
        if not line.get("quote_id"):
            evidence["review_reference"] = word(data.get("order_review_reference"),"订单行与本报价的对应凭据",500)
            evidence["review_reason"] = word(data.get("order_review_reason"),"行项目对应理由",800)
    else:
        if data.get("order_line_id"):
            raise QuoteError("旧订单凭据无可验证的行号，只能按整单复核。")
        evidence.update(line_id="", match="reviewed_document",
                        review_reference=word(data.get("order_review_reference"),"人工核实依据",500),
                        review_reason=word(data.get("order_review_reason"),"订单与本报价商品和数量的对应理由",800))
    for row in QuoteRevision.objects.filter(action="order",quote__customer_id__in=family).values_list("snapshot",flat=True):
        previous = row.get("order_link") or {}
        if row.get("order_event_id")==event.pk or previous.get("document_reference")==document:
            if not previous.get("line_id") or not evidence["line_id"] or previous["line_id"]==evidence["line_id"]:
                raise QuoteError("此订单或订单行已关联其他报价。",409)
    return evidence
