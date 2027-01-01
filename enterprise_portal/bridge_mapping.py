"""Validate master data at the origin. Keep commercial facts local to their order."""
from datetime import date
from decimal import Decimal, InvalidOperation

from django.db import transaction
from .bridge_connection import audit,client_for,locked,touch
from .bridge_service import lock_queue,bump
from .bridge_remote import MASTER, Problem, master, get
from .bridge_snapshot import state

LABELS={
    'customers':'客户','suppliers':'供应商','items':'成品','materials':'原料',
    'product_uoms':'成品每件单位','uoms':'采购单位','warehouse':'原料仓','wip_warehouse':'生产在制仓',
    'finished_warehouse':'成品仓','rejected_warehouse':'不合格品仓','expense_account':'费用科目',
    'income_account':'收入科目','receivable_account':'应收科目','payable_account':'应付科目',
    'bank_account':'收付科目','cost_center':'成本中心','mode_of_payment':'收付方式',
    'price_list':'销售价目表','buying_price_list':'采购价目表',
}
LOCAL={'customers','suppliers','items','materials','product_uoms','uoms'}


def choices(order):
    result={key:set() for key in LOCAL}
    if order:
        snap=state(order)
        result['customers'].add(order.customer)
        result['items'].update(snap['items'])
        result['product_uoms'].update(snap['items'])
        for code,line in snap['materials'].items():
            result['suppliers'].add(line.details.get('vendor'))
            result['materials'].update((code,line.details.get('erp_master')))
            result['uoms'].add(line.details.get('unit'))
    return {k:sorted(v for v in vals if v) for k,vals in result.items()}


def mapping_rows(conn,order):
    local=choices(order)
    for key,label in LABELS.items():
        for source in local.get(key,['']):
            value=conn.mappings.get(key,'') if not source else conn.mappings.get(key,{}).get(source,'')
            yield dict(key=key,label=label,source=source,value=value)


def update_mapping(owner,conn,revision,order,key,source,target):
    if (key not in MASTER or (key in LOCAL and source not in choices(order)[key])
            or (key not in LOCAL and source)):
        raise Problem('请选择当前订单的有效资料。')
    client=client_for(conn)
    doc=master(client,key,target,conn.company,conn.currency)
    if key=='product_uoms':
        sku=conn.mappings.get('items',{}).get(source)
        if not sku or get(client,'Item',sku).get('stock_uom')!=target:
            raise Problem('请先映射成品，并确认每件与库存单位一一对应。')
    if key=='uoms':
        rows=[r for r in state(order)['materials'].values() if r.details.get('unit')==source]
        for row in rows:
            values=conn.mappings.get('materials',{})
            sku=values.get(row.details['material']) or values.get(row.details.get('erp_master'))
            if not sku or get(client,'Item',sku).get('stock_uom')!=target:
                raise Problem('请先映射对应的原料，并确认库存单位一一对应。')
    with transaction.atomic():
        conn=locked(owner,revision)
        mapping=conn.mappings
        if source:
            old=mapping.setdefault(key,{}).get(source,'')
            mapping[key][source]=target
            if key=='items' and mapping.get('product_uoms',{}).get(source)!=doc.get('stock_uom'):
                mapping.get('product_uoms',{}).pop(source,None)
        else:
            old=mapping.get(key,'')
            mapping[key]=target
        if key.endswith('warehouse'):
            warehouses=[v for k,v in mapping.items() if k.endswith('warehouse')]
            if len(set(warehouses))!=len(warehouses):
                raise Problem('原料、在制、成品及不合格品仓需分开管理。')
        touch(conn)
        audit(conn,owner,'基础资料核对',order=order,key=key,source=source,previous=old,target=target,
              revision=conn.revision)


def number(text):
    try:
        n=Decimal(text)
        if (not n.is_finite() or n<=0 or n>=10**15 or n.as_tuple().exponent < -6 or len(text)>24):
            raise ValueError
        return format(n,'f')
    except (InvalidOperation,ValueError,TypeError):
        raise Problem('请输入大于零的数值，最多 6 位小数。') from None


def day(text):
    try:
        return date.fromisoformat(text).isoformat()
    except (ValueError,TypeError):
        raise Problem('请核对业务日期。') from None


def committed_keys(queue):
    return set(queue.documents.exclude(state='rejected',name='',docstatus=None).values_list('key',flat=True))


def basis_locked(queue,keys,field,source):
    target=('pinv:' if field=='purchase_bills' else 'pr-return:')+source
    return (source in queue.parameters.get('supplier_adjustments',{}) or
            target in keys or 'pinv-credit:'+source in keys)


@transaction.atomic
def update_parameter(owner,oid,revision,version,data):
    from .trade_domains import for_owner
    conn,queue,order=lock_queue(owner,oid,revision,version)
    key=data.get('field','')
    domains=for_owner(order.owner_id)
    if ((key in ('rates','sales_date') and not domains.sales) or
            (key in ('purchase_dates','purchase_bills','supplier_returns') and not domains.production)):
        raise Problem('该业务范围已暂停，暂不可调整依据。')
    source=data.get('source','')
    value=data.get('value','').strip()
    ref=data.get('reference','').strip()
    if len(ref)>120:
        raise Problem('凭证编号过长。')
    snap=state(order)
    if key=='rates' and source in snap['items']:
        actual=number(value)
    elif key=='purchase_dates' and source in snap['materials']:
        actual=day(value)
    elif key=='sales_date' and not source:
        actual=day(value)
    elif key in ('purchase_bills','supplier_returns') and ref:
        ids={str(s.pk) for s in snap['groups']['stock'] if s.details.get('movement')=='到货验收'}
        if source not in ids:
            raise Problem('请从已验收物料中选择对应记录。')
        if basis_locked(queue,committed_keys(queue),key,source):
            raise Problem('已登记调整依据或已发起对应单据，请刷新核对原单，不可覆盖历史凭证。')
        when=day(data.get('day',''))
        if key=='purchase_bills':
            source='pinv:'+source
            actual={'bill_no':ref,'bill_date':when,'amount':number(value)}
            if data.get('due_date'):
                actual['due_date']=day(data['due_date'])
        else:
            actual={'reference':ref,'day':when,'confirmed':True,'qty':number(value)}
    else:
        raise Problem('请核对本单业务资料及凭证号。')
    if source:
        queue.parameters.setdefault(key,{})[source]=actual
    else:
        queue.parameters[key]=actual
    bump(queue)
    audit(conn,owner,'确认业务依据',order=order,key=key,source=source,value=actual,version=queue.version)
