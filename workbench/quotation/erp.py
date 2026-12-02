from decimal import Decimal
from hashlib import sha256
import json

from django.conf import settings
from django.utils import timezone
from workbench.customers.service import customer_family_ids
from workbench.models import CustomerERPBinding, CustomerERPIdentity
from .pricing import QuoteError, word
from .service import customer_draft


def handoff(rev, query):
    required = {"revision","quantity","company","item_code"}
    if not required.issubset(query) or set(query) - required - {"sample_item_code"} or str(rev.number) != query.get("revision"):
        raise QuoteError("请选择当前报价版本、数量档、公司与商品编号。",409)
    draft = customer_draft(rev)
    if not draft["confirmed"] or draft["valid_until"] < timezone.localdate().isoformat():
        raise QuoteError("需要有效期内已确认的报价。",409)
    tier = next((t for t in draft["tiers"] if t["quantity"] == query["quantity"]),None)
    if not tier:
        raise QuoteError("请选择有效的数量档。",409)
    mappings = rev.snapshot["pricing"]["approved_rule"].get("erp",{})
    if not isinstance(mappings,dict):
        raise QuoteError("ERP 映射配置无效。",409)
    company, item = word(query["company"],"公司",140), word(query["item_code"],"ERP 商品编号",140)
    if company != mappings.get("company") or item != mappings.get("item_code"):
        raise QuoteError("所选公司或商品与已批准的 ERP 映射不符。",409)
    floor = rev.snapshot["pricing"]["approved_rule"].get("sku_floor") or {}
    mapped_product = mappings.get("product") or floor.get("product")
    mapped_spec = mappings.get("specification") or floor.get("specification")
    if mapped_product != draft["product"] or (mapped_spec and mapped_spec != draft["specification"]):
        raise QuoteError("请在已批准的 ERP 商品映射中核实本报价品名及适用规格。",409)
    family = customer_family_ids(rev.quote.customer)
    site = getattr(settings,"TRADELOOM_ERPNEXT_INSTANCE_ID","")
    if not site:
        raise QuoteError("缺少已配置的 ERP 实例。",409)
    names = set(CustomerERPIdentity.objects.filter(customer_id__in=family,instance=site).values_list("name",flat=True))
    names.update(CustomerERPBinding.objects.filter(event__customer_id__in=family,instance=site).values_list("customer_name",flat=True))
    if len(names) != 1:
        raise QuoteError("当前 ERP 实例缺少唯一已核实的客户绑定。",409)
    payload = {"company":company,"party_name":names.pop(),
               "transaction_date":timezone.localdate(rev.created_at).isoformat(),"valid_till":draft["valid_until"],
               "currency":draft["currency"],"items":[{"item_code":item,
               "qty":tier["quantity"],"rate":tier["unit_price"],"uom":{"m":"Meter","yd":"Yard","pc":"Nos"}[draft["unit"]]}]}
    if Decimal(tier["sample_extra"]):
        options = mappings.get("sample_item_codes",[])
        if not isinstance(options,list) or any(not isinstance(code,str) for code in options):
            raise QuoteError("请核对已批准的打样费项目清单。",409)
        allowed = set(options)
        default = mappings.get("sample_item_code")
        if default:
            allowed.add(word(default,"打样费项目",140))
        code = query.get("sample_item_code") or default or (next(iter(allowed)) if len(allowed)==1 else None)
        if not code or code not in allowed or code == item:
            raise QuoteError("请在报价规则中配置并选择独立的 ERP 打样费项目。",409)
        payload["items"].append({"item_code":word(code,"打样费项目",140),"qty":"1","rate":tier["sample_extra"],"uom":"Nos"})
    key = sha256(json.dumps([site,rev.quote_id,rev.number,payload],sort_keys=True).encode()).hexdigest()
    return {"quote_id":rev.quote_id,"revision":rev.number,"quantity":tier["quantity"],
            "idempotency_key":key,"payload":payload}
