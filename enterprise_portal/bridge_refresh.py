"""Pull-only reconciliation. Neither the scheduler nor a refresh can post documents."""
from datetime import timedelta
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from workbench.erpnext.client import ErpNextError
from .bridge_connection import client_for, audit, validate_company
from .bridge_remote import get, Problem, safe_error
from .bridge_service import lock_queue, verification, apply_read, proposals, bump, LIVE
from .bridge_models import ErpOrder


def reconcile(owner, oid, revision, version, *, automatic=False):
    with transaction.atomic():
        conn,queue,order=lock_queue(owner,oid,revision,version)
        # Never let an overlapping read take ownership of a running write. For a
        # crashed process only a final remote status can resolve a pending submit.
        docs=list(queue.documents.filter(state__in=(*LIVE,'conflict','unknown','sending')).exclude(
            state='sending',updated__gte=timezone.now()-timedelta(minutes=5)).exclude(name='').order_by('pk'))
    checked=[]
    try:
        client=client_for(conn)
        validate_company(client,conn.company,conn.currency)
        for doc in docs:
            fresh=get(client,doc.doctype,doc.name)
            if doc.state in ('sending','unknown') and doc.docstatus==0 and fresh.get('docstatus')==0:
                continue
            # Work Orders depend on the new SO and Manufacture readbacks in this batch.
            result=None if doc.doctype=='Work Order' else verification(doc.doctype,doc.payload,fresh,conn.company)
            checked.append((doc.pk,result,fresh))
        error=''
    except (ErpNextError,Problem) as exc:
        error=safe_error(exc) if isinstance(exc,ErpNextError) else str(exc)
    with transaction.atomic():
        conn,queue,order=lock_queue(owner,oid,revision,version)
        actor=None if automatic else owner
        if error:
            bump(queue,error=error)
            audit(conn,actor,'刷新失败',order=order,reason=error,retry=queue.retry_after.isoformat())
            return queue
        for pk,result,fresh in sorted(checked,key=lambda entry:entry[1] is None):
            doc=queue.documents.get(pk=pk)
            before=doc.state,doc.modified,doc.current
            if doc.doctype=='Work Order':
                from .bridge_workorder_binding import verify
                result=verify(order,queue,conn,doc,fresh)
            if doc.doctype=='Work Order' and result[0]=='conflict':
                doc.state,doc.note='conflict',result[2][:480]
                doc.revision+=1
                doc.save()
            elif not (doc.state=='cancelled' and result[0]=='cancelled'):
                apply_read(doc,result,fresh)
            if before!=(doc.state,doc.modified,doc.current):
                audit(conn,actor,'远端回读',order=order,key=doc.key,name=doc.name,state=doc.state,
                      previous=before[0],modified=doc.modified,result=doc.note)
        plans=proposals(conn,queue,order)
        bump(queue,checked=True)
        pending=any(p['blocked'] or not p['document'] or p['document'].state!='posted' for p in plans.values())
        if not pending:
            queue.pending=False
            queue.save(update_fields=['pending'])
        if not automatic:
            audit(conn,owner,'核对本单',order=order,count=len(checked),pending=pending)
        return queue


def run_batch(limit):
    ready=ErpOrder.objects.filter(connection__enabled=True).filter(
        Q(retry_after__isnull=True)|Q(retry_after__lte=timezone.now()))
    result=dict(checked=0,failed=0,changed=0)
    for queue in ready.select_related('connection__owner').order_by('updated')[:limit]:
        conn=queue.connection
        try:
            q=reconcile(conn.owner,queue.pk,conn.revision,queue.version,automatic=True)
        except Problem:
            result['changed']+=1
        else:
            result['failed' if q.error else 'checked']+=1
    return result
