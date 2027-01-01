"""Durable reservations, business review and exact read-back across two databases."""
import hashlib
import json
import re
from datetime import timedelta

from django.db import transaction, IntegrityError
from django.utils import timezone
from workbench.erpnext.client import ErpNextError
from workbench.models import ErpNextDraftOperation
from . import bridge_remote as remote
from . import bridge_orders, bridge_stock, bridge_factory, bridge_finance, bridge_master
from .bridge_connection import locked, client_for, validate_company, stock_offset, audit
from .bridge_models import ErpDocument, ErpOrder
from .bridge_remote import Problem, safe_error
from .models import TradeOrder
from .bridge_snapshot import state

PLANNERS = (bridge_orders, bridge_stock, bridge_factory, bridge_finance)
LIVE = ('draft','posted')
STATES = {'draft':'草稿待审','posted':'已提交','cancelled':'已撤销','sending':'待查回执',
          'unknown':'结果待查','conflict':'差异待核','rejected':'未受理'}
DEFINITE = {'unauthorized','forbidden','invalid_arguments','rate_limited','not_found'}


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',',':'))
    return hashlib.sha256(raw.encode()).hexdigest()


def links_for(records):
    return {k:{'name':d.name,'docstatus':d.docstatus,'data':d.current}
            for k,d in records.items() if d.state in LIVE}


def legacy_matches(conn, plan):
    if plan['doctype'] != 'Purchase Order':
        return []
    payload = plan['payload']
    rows = ErpNextDraftOperation.objects.filter(instance_id=conn.instance,owner_id=conn.owner_id,
                                                doctype='Purchase Order').exclude(remote_name='')
    used = ErpDocument.objects.filter(origin=conn.origin,doctype='Purchase Order').values('name')
    matches = set()
    for row in rows.exclude(remote_name__in=used).only('remote_name','request_payload'):
        p = row.request_payload or {}
        if p.get('supplier') == payload.get('supplier') and {r.get('item_code') for r in p.get('items',[])} & {
                r.get('item_code') for r in payload.get('items',[])}:
            matches.add(row.remote_name)
    return sorted(matches)


def proposals(conn, tracking, order):
    snap = state(order)
    records = {doc.key:doc for doc in tracking.documents.all().order_by('pk')}
    links = links_for(records)
    config = dict(conn.mappings,company=conn.company,currency=conn.currency,order=tracking.parameters)
    result = {}
    for planner in PLANNERS:
        planned = planner.plans(order,snap,config,links)
        if planner is bridge_finance and tracking.parameters.get('supplier_adjustments'):
            from .bridge_supplier_credit import adjust
            planned = adjust(order,snap,config,links,planned)
        for p in planned:
            key = p['key']
            if (key in result or not re.fullmatch(r'[a-z0-9:_-]{1,120}',key)
                    or p['doctype'] not in remote.DOCUMENTS):
                raise Problem('业务事件重复或格式不符，请先核对订单来源。')
            doc = records.get(key)
            blocked = p['reason']
            if key.startswith('produce:') and p['payload'].get('work_order'):
                # Never authorize a work-order manufacture from a stale style binding.
                bound = [d for d in records.values() if d.doctype=='Work Order'
                         and d.name==p['payload']['work_order'] and d.key.startswith('wo:')]
                if len(bound)!=1:
                    blocked='工单关联缺失或重复，请核实原单。'
                else:
                    p['requires'] = list(dict.fromkeys([*p['requires'],'so',bound[0].key]))
            if key.startswith('po:') and (not doc or doc.state == 'rejected'):
                material = order.steps.filter(pk=p['source'],kind='material').first()
                if material and any(
                        d.key.startswith('po:') and d.key != key and d.state != 'rejected'
                        and d.source.details.get('material') == material.details.get('material')
                        for d in records.values()):
                    blocked = '同一物料的旧版本仍有关联或未确认的采购单，请先核对旧单。'
            p['digest'] = digest([p['source'],p['doctype'],p['payload']])
            for dep in p['requires']:
                if dep not in links or links[dep]['docstatus'] != 1:
                    blocked = blocked or '请先核实并提交前置单据 '+dep
            if doc and doc.state!='rejected' and doc.digest!=p['digest']:
                blocked = blocked or '本地业务依据已变更，请核对两端差异。'
            p.update(document=doc,blocked=blocked or ('' if p['payload'] else '缺少有效业务数据。'),
                     legacy=legacy_matches(conn,p) if (not doc or doc.state=='rejected') and p['payload'] else [])
            result[key] = p
    for key,doc in records.items():
        if doc.doctype=='Work Order':
            source=doc.payload.get('source')
            design=snap['items'].get(source)
            sale=records.get('so')
            valid=(design and design.pk==doc.source_id and key==f'wo:{design.pk}'
                   and doc.state=='posted' and doc.docstatus==1 and doc.origin==conn.origin
                   and doc.name==tracking.parameters.get('work_orders',{}).get(source)
                   and doc.current.get('company')==conn.company and doc.current.get('name')==doc.name
                   and doc.current.get('modified')==doc.modified and sale and doc.payload.get('sales_order')==sale.name
                   and sale.state=='posted' and doc.digest==digest([design.pk,doc.doctype,doc.payload]))
            result[key]=dict(key=key,doctype=doc.doctype,document=doc,label=doc.label,source=doc.source_id,
                             blocked='' if valid else '请核对 ERP 工单与本款及销售原单的关联。',
                             requires=['so'],payload=doc.payload,digest=doc.digest,legacy=[])
            continue
        if key not in result:
            result[key] = dict(key=key,doctype=doc.doctype,document=doc,label=doc.label,source=doc.source_id,
                               blocked='原始业务已调整或撤回，请核对远端记录。',requires=[],payload={},legacy=[])
    # A blocked predecessor cannot authorize a later posting, even if its ERP ID still exists.
    for _ in range(len(result)):
        changed = False
        for p in result.values():
            if not p['blocked'] and any(result.get(k,{}).get('blocked',True) for k in p['requires']):
                p['blocked']='前置业务存在差异，请先核对。'
                changed=True
        if not changed:
            break
    return result


def lock_queue(owner, order_id, revision, version, *, create=False):
    conn = locked(owner,revision)
    order = TradeOrder.objects.select_for_update().filter(owner=owner,pk=order_id).first()
    if not order:
        raise Problem('未找到本企业的订单。')
    queue = ErpOrder.objects.select_for_update().filter(order=order,connection=conn).first()
    if create and not queue:
        queue = ErpOrder.objects.create(order=order,connection=conn)
        audit(conn,owner,'纳入核对',order=order)
    elif not queue or str(queue.version) != str(version):
        raise Problem('业务已发生变化，请重新核对。')
    return conn,queue,order


def bump(queue, *, error='', checked=False):
    queue.version += 1
    queue.updated = timezone.now()
    queue.pending = True
    queue.error = error[:300]
    if error:
        queue.attempts = min(queue.attempts+1, 12)
        queue.retry_after = queue.updated + timedelta(seconds=min(3600,15*2**queue.attempts))
    else:
        queue.attempts = 0
        queue.retry_after = None
    if checked:
        queue.checked = queue.updated
    queue.save()


@transaction.atomic
def enroll(owner, oid, revision):
    return lock_queue(owner,oid,revision,0,create=True)[1]


def verification(kind,payload,fresh,company):
    reasons = bridge_master.verify(kind,payload,fresh,company=company)
    view = bridge_master.project(kind,fresh)
    if (not view or fresh.get('company')!=company or not fresh.get('modified') or
            type(fresh.get('docstatus')) is not int or fresh['docstatus'] not in (0,1,2)):
        raise Problem('单据公司、版本或状态无法核实。')
    if fresh['docstatus']==2:
        return 'cancelled',view,'ERPNext 已撤销，请确认库存与账务影响。'
    if reasons:
        return 'conflict',view,'、'.join(reasons)[:480]
    return ('draft' if fresh['docstatus']==0 else 'posted'),view,''


def apply_read(doc, checked, fresh):
    status,view,note = checked
    if doc.docstatus==2 or (doc.docstatus==1 and fresh['docstatus']==0):
        # Retain the last confirmed posting. A second stale read is not a new draft.
        doc.state,doc.note='conflict','已提交或已撤销的记录发生状态回退，请核实账套。'
        doc.checked=timezone.now()
        doc.revision+=1
        doc.save()
        return
    doc.name,doc.docstatus,doc.modified=fresh['name'],fresh['docstatus'],fresh['modified']
    doc.state,doc.current,doc.note=status,view,note
    doc.checked=timezone.now()
    doc.revision += 1
    doc.save()


def review(conn,queue,order,key,approval):
    from .trade_domains import for_owner
    domains = for_owner(order.owner_id)
    if ((key.split(':')[0] in ('po','issue','pr','pr-return','produce','pinv','pinv-credit') and not domains.production)
            or (key.split(':')[0] in ('so','dispatch','sinv','sinv-credit') and not domains.sales)):
        raise Problem('该业务范围已暂停，暂不可发送。')
    plans=proposals(conn,queue,order)
    p=plans.get(key)
    if not p or p['blocked']:
        raise Problem(p['blocked'] if p else '找不到当前业务依据。')
    if p['doctype'] not in remote.DOCUMENTS:
        raise Problem('只读关联不能建单或提交。')
    if p['doctype']=='Payment Entry':
        party=p['payload'].get('party_type')
        if not (party=='Customer' and domains.sales or party=='Supplier' and domains.production):
            raise Problem('该收付业务范围已暂停，暂不可发送。')
    if approval!=p['digest'] or not order.steps.filter(pk=p['source']).exists():
        raise Problem('审核内容已变化，请重新复核。')
    d=p['document']
    if d and (d.origin!=conn.origin or d.doctype!=p['doctype']):
        raise Problem('单据所属账套不一致。')
    return p


def upstream(client,queue,p,company):
    for key in p['requires']:
        doc=queue.documents.get(key=key)
        fresh=remote.get(client,doc.doctype,doc.name)
        if doc.doctype=='Work Order':
            from .bridge_workorder_binding import verify
            status,view,_=verify(queue.order,queue,queue.connection,doc,fresh)
        else:
            status,view,_=verification(doc.doctype,doc.payload,fresh,company)
        if status!='posted' or view!=doc.current or fresh['modified']!=doc.modified:
            raise Problem('前置单据 '+doc.name+' 已变化，请先刷新本单的 ERP 状态。')


def reserve(conn,queue,order,p,action):
    doc=p['document']
    if action=='create':
        if doc and (doc.state!='rejected' or doc.name):
            raise Problem('已有关联或待查回执，不能重复建单。')
        doc = doc or ErpDocument(tracking=queue,key=p['key'],origin=conn.origin,doctype=p['doctype'])
        doc.label,doc.source_id=p['label'][:200],p['source']
        doc.payload,doc.digest=p['payload'],p['digest']
    elif action!='submit' or not doc or doc.state!='draft' or doc.docstatus!=0:
        raise Problem('仅可提交已核对的草稿。')
    doc.state,doc.note='sending','发送结果待核实，禁止重复发送。'
    doc.revision+=1
    doc.save()
    bump(queue)
    audit(conn,order.owner,'申请建单' if action=='create' else '批准提交',order=order,key=doc.key,
          name=doc.name,basis=doc.digest,source=doc.source_id,version=queue.version,configuration=conn.revision)
    return doc


def finish(owner, doc, action, *, fresh=None, name='', failure='', definite=False):
    with transaction.atomic():
        queue=ErpOrder.objects.select_for_update().get(pk=doc.tracking_id,connection__owner=owner)
        item=ErpDocument.objects.select_for_update().get(pk=doc.pk)
        if item.revision != doc.revision or item.state!='sending':
            raise Problem('回执已有更新，请刷新核对。')
        if fresh is not None:
            checked=verification(item.doctype,item.payload,fresh,queue.connection.company)
            apply_read(item,checked,fresh)
        else:
            item.state=('rejected' if action=='create' else 'draft') if definite else 'unknown'
            item.note=failure[:520]
            if name:
                item.name=name
            item.revision+=1
            item.save()
        bump(queue,error=failure,checked=bool(fresh))
        audit(queue.connection,owner,'写入回执',order=queue.order,key=item.key,state=item.state,
              name=item.name,modified=item.modified,result=item.note)
        return item


def effect(owner, oid, revision, version, key, approval, action, *, name='', distinct=False):
    """Preflight outside locks. Commit the reservation before the first mutating request."""
    if action not in ('create','submit','link'):
        raise Problem('不支持此操作。')
    with transaction.atomic():
        conn,queue,order=lock_queue(owner,oid,revision,version)
        p=review(conn,queue,order,key,approval)
        doc=p['document']
        if action=='create' and p['legacy'] and not distinct:
            raise Problem('发现可能重复的采购草稿，请先核对原单。')
        if action=='link' and doc and (doc.name or doc.state not in ('sending','unknown','rejected')):
            raise Problem('不可另行覆盖已有单据。')
    client=client_for(conn)
    company=validate_company(client,conn.company,conn.currency)
    if stock_offset(company) != conn.mappings.get('received_not_billed',''):
        raise Problem('ERPNext 公司的存货核算设置已改变，请重新验证连接并复核科目。')
    upstream(client,queue,p,conn.company)
    if action=='submit':
        if not doc or doc.state!='draft':
            raise Problem('提交前请先核实草稿。')
        name=doc.name
    if action!='create':
        fresh=remote.get(client,p['doctype'],name)
        checked=verification(p['doctype'],p['payload'],fresh,conn.company)
        if checked[0] not in LIVE:
            raise Problem(checked[2])
        if action=='submit' and (checked[0]!='draft' or doc.modified!=fresh['modified'] or doc.current!=checked[1]):
            raise Problem('ERPNext 草稿已变化，请先刷新后重新审核。')
    with transaction.atomic(durable=True):
        conn,queue,order=lock_queue(owner,oid,revision,version)
        p=review(conn,queue,order,key,approval)
        if action=='create' and p['legacy'] and not distinct:
            raise Problem('有待核对的采购草稿，不能重复建单。')
        if action=='link':
            if ErpDocument.objects.filter(origin=conn.origin,doctype=p['doctype'],name=name).exists():
                raise Problem('该 ERPNext 单据已关联其他业务。')
            item = p['document'] or ErpDocument(tracking=queue,key=key,origin=conn.origin,doctype=p['doctype'])
            item.label,item.source_id=p['label'][:200],p['source']
            item.payload,item.digest=p['payload'],p['digest']
            apply_read(item,checked,fresh)
            bump(queue,checked=True)
            audit(conn,owner,'核对关联',order=order,key=key,name=name,state=item.state,basis=approval)
            return item
        item=reserve(conn,queue,order,p,action)
    submit = action=='submit'
    target=item.name
    sent=False
    try:
        target=remote.write(client,item.doctype,fresh if submit else item.payload,submit=submit)
        sent=True
        current=remote.get(client,item.doctype,target)
        if submit and current.get('docstatus') == 0:
            raise Problem('已收到提交回执，但仍读到原草稿，等待最终状态。')
        return finish(owner,item,action,fresh=current)
    except (ErpNextError, Problem, IntegrityError) as exc:
        definite=not sent and isinstance(exc,ErpNextError) and exc.code in DEFINITE
        failure=safe_error(exc) if isinstance(exc,ErpNextError) else '回执未能核对，请按原单号检查。'
        if not definite:
            failure+=' 未知结果不能重发。'
        try:
            finish(owner,item,action,name=target,failure=failure,definite=definite)
        except IntegrityError:
            finish(owner,item,action,failure='回执单号已有绑定，请核对来源。')
        raise Problem(failure) from None
