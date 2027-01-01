import uuid
from urllib.parse import urlencode
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.db.models import Q
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import render,redirect,get_object_or_404
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_http_methods
from workbench.erpnext.client import ErpNextError

from . import bridge_connection as connection, bridge_mapping as mapping, bridge_remote as remote
from . import bridge_service as service
from .bridge_balance_panel import panel
from .bridge_factory import job_progress
from .bridge_refresh import reconcile
from .bridge_models import ErpOrder,ErpConnection,ErpAudit
from .models import TradeOrder
from .email_login import is_verified_enterprise_session
from .policy import can_view_business_workflows
from .trade_domains import for_owner
from .bridge_snapshot import state

PAGES={'orders':'订单与单据','masters':'基础资料','connection':'连接设置','history':'核对记录'}
ACTIONS={'connect':'连接及公司已核验。','pause':'连接已暂停。','mapping':'基础资料已核验。','enroll':'已纳入核对。',
         'catalog':'已核实并保存选中的基础资料。','credit_basis':'已记录冲销依据，请继续核对单据。',
         'parameter':'本单业务依据已保存。','refresh':'已核对 ERPNext 记录。','create':'请检查草稿回执。',
         'submit':'请检查提交回执。','link':'已核对并关联原单。','work_order':'已核对并关联现有工单。'}
FIELDS={'customer':'客户','supplier':'供应商','party':'往来单位','company':'公司','currency':'币种',
        'return_against':'冲销原单','work_order':'生产工单','bom_no':'物料清单',
        'transaction_date':'单据日期','posting_date':'记账日','delivery_date':'交货日','schedule_date':'计划到货',
        'due_date':'到期日','purpose':'用途','reference_no':'凭证编号','paid_amount':'支付金额',
        'received_amount':'收到金额','paid_from':'转出科目','paid_to':'转入科目','debit_to':'应收科目',
        'credit_to':'应付科目','bill_no':'供应商发票','bill_date':'开票日','terms':'付款约定','remarks':'备注'}


def _action(request,conn,order):
    data=request.POST
    user=request.user
    action=data.get('action')
    rev=data.get('revision','')
    version=data.get('version','')
    if any(len(data.getlist(k))!=1 for k in data) or action not in ACTIONS or data.get('confirm')!='yes':
        raise remote.Problem('请确认本次操作及业务依据。')
    if action=='connect':
        if data.get('api_key') and not (request.is_secure() or request.META.get('REMOTE_ADDR') in ('127.0.0.1','::1')):
            raise remote.Problem('请输入本机服务端配置，或通过 HTTPS 访问后再设置凭据。')
        connection.connect(user,rev,data.get('company','').strip(),data.get('api_key','').strip(),
                           data.get('api_secret','').strip(),data.get('environment')=='yes')
    elif not conn:
        raise remote.Problem('请先绑定公司。')
    elif action=='pause':
        connection.pause(user,rev)
    elif action=='mapping':
        mapping.update_mapping(user,conn,rev,order,data.get('field',''),data.get('source',''),data.get('value','').strip())
    elif not order:
        raise remote.Problem('请先选择业务订单。')
    elif action=='enroll':
        service.enroll(user,order.pk,rev)
    elif action=='catalog':
        from .bridge_catalog import apply
        apply(user,order.pk,rev,version,data)
    elif action=='credit_basis':
        from .bridge_credit_forms import record
        record(user,order.pk,rev,version,data)
    elif action=='work_order':
        from .bridge_workorder_binding import bind
        bind(user,order.pk,rev,version,data.get('source',''),data.get('name','').strip())
    elif action=='refresh':
        result=reconcile(user,order.pk,rev,version)
        if result.error:
            raise remote.Problem(result.error)
    elif action=='parameter':
        mapping.update_parameter(user,order.pk,rev,version,data)
    else:
        service.effect(user,order.pk,rev,version,data.get('key',''),data.get('approval',''),action,
                       name=data.get('name','').strip(),distinct=data.get('distinct')=='yes')
    return action


def _card(p):
    doc=p['document']
    p['state']=service.STATES.get(doc.state,'待核对') if doc else ('缺资料' if p['blocked'] else '可建单')
    p['can_create']=not p['blocked'] and (not doc or doc.state=='rejected')
    p['can_link']=not p['blocked'] and (not doc or not doc.name and doc.state in ('rejected','unknown','sending'))
    p['can_submit']=not p['blocked'] and doc and doc.state=='draft'
    p['fields']=[(label,p['payload'][field]) for field,label in FIELDS.items() if p['payload'].get(field) is not None]
    return p


@never_cache
@sensitive_post_parameters('api_key','api_secret')
@require_http_methods(['GET','POST'])
def bridge(request):
    if not is_verified_enterprise_session(request) or not can_view_business_workflows(request.user):
        return HttpResponseForbidden('仅限已验证的企业业务负责人。')
    owner=request.user
    orders=TradeOrder.objects.filter(owner=owner)
    order=None
    if request.GET.get('order'):
        try:
            oid=uuid.UUID(request.GET['order'])
        except ValueError:
            raise Http404 from None
        order=get_object_or_404(orders,pk=oid)
    conn=ErpConnection.objects.filter(owner=owner).first()
    tab=request.GET.get('tab') or ('orders' if conn else 'connection')
    if tab not in PAGES:
        raise Http404
    error=''
    if request.method=='POST':
        try:
            action=_action(request,conn,order)
            query=dict(tab=tab,done=action)
            if order:
                query['order']=order.pk
            return redirect(reverse('enterprise-erp-bridge')+'?'+urlencode(query))
        except (remote.Problem,ErpNextError,IntegrityError) as exc:
            error=(str(exc) if isinstance(exc,remote.Problem) else remote.safe_error(exc)
                   if isinstance(exc,ErpNextError) else '记录已变化，请重新核对后再操作。')
            conn=ErpConnection.objects.filter(owner=owner).first()
    q=request.GET.get('q','').strip()[:120]
    queue=ErpOrder.objects.filter(order=order,connection=conn).first() if conn and order else None
    context=dict(conn=conn,order=order,queue=queue,tabs=PAGES,tab=tab,q=q,labels=mapping.LABELS.items(),
                 error=error,notice=ACTIONS.get(request.GET.get('done')) if not error else None)
    try:
        if tab=='connection':
            context['endpoint'],context['instance']=connection.endpoint()
        elif tab=='history':
            history=ErpAudit.objects.filter(connection=conn).select_related('actor','order')
            if order:
                history=history.filter(order=order)
            context['page']=Paginator(history,40).get_page(request.GET.get('page'))
        elif conn and tab=='masters':
            context['rows']=list(mapping.mapping_rows(conn,order))
            if order and queue and conn.enabled and request.GET.get('suggest')=='1':
                from .bridge_catalog import preview
                context['catalog']=preview(owner,order.pk,conn.revision,queue.version)
            field=request.GET.get('field')
            if field in remote.MASTER and conn.enabled:
                context.update(field=field,field_label=mapping.LABELS[field])
                context['matches']=remote.search(connection.client_for(conn),remote.MASTER[field],q,conn.company)
        elif conn and order and queue:
            plans=service.proposals(conn,queue,order)
            context['cards']=[_card(p) for p in plans.values()]
            snap=state(order)
            context['balances']=panel(order,queue,conn)
            if conn.enabled:
                from .bridge_credit_forms import context as credit_context
                context['adjustments']=credit_context(order,queue,conn)
                match=request.GET.get('recover','')
                if match and request.method=='GET' and match in plans:
                    from .bridge_recovery import candidates
                    plans[match]['matches']=candidates(owner,order.pk,conn.revision,queue.version,match)
            if for_owner(owner.pk).production:
                sale=plans.get('so') or {}
                if (conn.enabled and not sale.get('blocked') and sale.get('document')
                        and sale['document'].state=='posted'):
                    context['work_styles']=[code for code in snap['items']
                                            if code not in queue.parameters.get('work_orders',{})]
                try:
                    context['stages']=job_progress(order,snap)
                except (KeyError,ValueError,ArithmeticError,TypeError):
                    context['stage_error']='请核对本单工序、投入和日报。'
            context['rates']=[(code,queue.parameters.get('rates',{}).get(code,'')) for code in snap['items']]
            context['purchases']=list(snap['materials'])
            protected=mapping.committed_keys(queue)
            context['receipts']=[
                dict(pk=r.pk,details=r.details,
                     bill_locked=mapping.basis_locked(queue,protected,'purchase_bills',str(r.pk)),
                     return_locked=mapping.basis_locked(queue,protected,'supplier_returns',str(r.pk)))
                for r in snap['groups']['stock'] if r.details.get('movement')=='到货验收']
        elif conn and not order:
            context['allow_inbound']=for_owner(owner.pk).sales
            rows=orders.select_related('erp_tracking')
            if q:
                rows=rows.filter(Q(number__icontains=q)|Q(customer__icontains=q)|Q(erp_tracking__documents__name__icontains=q)).distinct()
            context['page']=Paginator(rows,25).get_page(request.GET.get('page'))
    except (remote.Problem,ErpNextError) as exc:
        context['error']=str(exc) if isinstance(exc,remote.Problem) else remote.safe_error(exc)
    return render(request,'enterprise_portal/bridge.html',context,status=400 if request.method=='POST' else 200)
