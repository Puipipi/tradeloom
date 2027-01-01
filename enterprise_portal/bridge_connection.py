"""One explicit owner/company binding, shared by native orders and existing ERP tools."""
import json
from urllib.parse import urlsplit
from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
from workbench.erpnext import api
from workbench.erpnext.client import ErpNextClient, ErpNextConfig, ErpNextError
from .bridge_models import ErpConnection, ErpAudit, ErpOrder
from .bridge_remote import Problem, get
from .operations_store import CredentialStore, StoreUnavailable, _protect


def endpoint():
    # Deployment operator chooses the destination, never an HTTP request parameter.
    # The local Nginx entry selects the configured Frappe site. Calling the
    # internal application port by IP would address a different, missing site.
    target = (getattr(settings, 'TRADELOOM_ERPNEXT_BASE_URL', '') or 'http://127.0.0.1:18080').rstrip('/')
    instance = getattr(settings, 'TRADELOOM_ERPNEXT_INSTANCE_ID', '') or 'local-erp'
    try:
        parsed = urlsplit(target)
        if (len(target) > 300 or parsed.username is not None or parsed.password is not None or
                parsed.query or parsed.fragment or not parsed.hostname or parsed.scheme not in ('http','https')
                or '\\' in target or any(c.isspace() for c in target) or len(instance)>128):
            raise ValueError
        if parsed.scheme == 'http' and parsed.hostname not in ('127.0.0.1','localhost','::1'):
            raise ValueError
        _ = parsed.port
    except ValueError:
        raise Problem('管理员指定的服务地址无效，远程连接须使用 HTTPS。') from None
    return target, instance


@sensitive_variables()
def client_for(connection, *, verifying=False):
    if not verifying and not connection.enabled:
        raise Problem('已暂停 ERPNext 连接，业务记录仍会保留。')
    if endpoint() != (connection.origin, connection.instance):
        raise Problem('服务器地址或实例已变化，原绑定已锁定，请恢复原配置核对。')
    try:
        if connection.protected:
            secret = json.loads(CredentialStore._unprotect(bytes(connection.protected)))
            if secret[:3] != [connection.owner_id,connection.origin,connection.instance]:
                raise ValueError
            key,password = secret[3:]
        else:
            key = getattr(settings,'TRADELOOM_ERPNEXT_API_KEY','')
            password = getattr(settings,'TRADELOOM_ERPNEXT_API_SECRET','')
        client = ErpNextClient(ErpNextConfig(connection.origin, connection.instance, key, password))
        client.bound_company = connection.company
        return client
    except (StoreUnavailable, AttributeError, TypeError, ValueError, OSError):
        raise Problem('无法读取当前服务账户的连接凭据，请重新配置。') from None


def validate_company(client, company, currency=None):
    doc = get(client,'Company',company)
    code = doc.get('default_currency')
    if not isinstance(code,str) or not code.isalpha() or len(code)!=3 or doc.get('is_group') or doc.get('disabled'):
        raise Problem('请选择启用的独立公司并确认本位币。')
    if currency and currency != code:
        raise Problem('企业本位币已变更，已暂停本次操作。')
    return doc


def stock_offset(company):
    if not company.get('enable_perpetual_inventory'):
        return ''
    account=company.get('stock_received_but_not_billed')
    if not account:
        raise Problem('请先核对 ERPNext 公司已收货未开票科目。')
    return account


def audit(conn, actor, event, *, order=None, key='', **info):
    return ErpAudit.objects.create(connection=conn,actor=actor,event=event,order=order,key=key,evidence=info)


def locked(owner, revision, *, enabled=True):
    conn = ErpConnection.objects.select_for_update().filter(owner=owner).first()
    if not conn or str(conn.revision)!=str(revision):
        raise Problem('连接或映射已变化，请刷新后重新检查。')
    if enabled and not conn.enabled:
        raise Problem('已暂停连接。')
    return conn


def touch(conn):
    conn.revision += 1
    conn.save()
    ErpOrder.objects.filter(connection=conn).update(
        pending=True,version=F('version')+1,updated=timezone.now(),attempts=0,retry_after=None)


@sensitive_variables()
def connect(owner, revision, company, key='', password='', environment=False):
    origin,instance = endpoint()
    old = ErpConnection.objects.filter(owner=owner).first()
    if not company or len(company)>160:
        raise Problem('请指定 ERPNext 公司全名。')
    if old and (old.origin,old.instance,old.company) != (origin,instance,company):
        raise Problem('已有账套绑定，不允许在原记录上直接换账套。')
    if bool(key)!=bool(password) or max(len(key),len(password))>512 or (environment and key):
        raise Problem('请成对提供 API 凭据或使用服务端配置。')
    sealed = bytes(old.protected) if old and not environment else b''
    if key:
        try:
            sealed = _protect(json.dumps([owner.pk,origin,instance,key,password]))
        except (StoreUnavailable,AttributeError,ValueError,OSError):
            raise Problem('当前平台不支持 Windows 账户保护，请使用服务器环境配置。') from None
    candidate = ErpConnection(owner=owner,origin=origin,instance=instance,company=company,protected=sealed)
    doc = validate_company(client_for(candidate), company, old.currency if old else None)
    try:
        with transaction.atomic():
            if old:
                conn = locked(owner, revision,enabled=False)
                conn.protected,conn.enabled,conn.checked=sealed,True,timezone.now()
                conn.mappings['received_not_billed']=stock_offset(doc)
                touch(conn)
            else:
                if str(revision)!='0':
                    raise Problem('请刷新连接设置。')
                conn = candidate
                conn.currency = doc['default_currency']
                conn.mappings['received_not_billed']=stock_offset(doc)
                conn.checked = timezone.now()
                conn.save(force_insert=True)
            audit(conn,owner,'连接验证',company=company,currency=conn.currency,revision=conn.revision)
            return conn
    except IntegrityError:
        raise Problem('该公司已绑定，请核实当前企业所有者。') from None


@transaction.atomic
def pause(owner,revision):
    conn = locked(owner,revision)
    conn.enabled = False
    touch(conn)
    audit(conn,owner,'暂停连接',revision=conn.revision)


class ScopedClientMiddleware:
    """Resolve lazily. No bridge query on unrelated requests and no process-wide client."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        def resolve():
            user = getattr(request,'user',None)
            if user and user.is_authenticated:
                conn = ErpConnection.objects.filter(owner_id=user.pk).first()
                if conn:
                    try:
                        return client_for(conn)
                    except Problem:
                        raise ErpNextError('invalid_configuration','ERPNext 连接已暂停或配置有变化') from None
                if ErpConnection.objects.exists():
                    return None
            return api.environment_client()
        token = api.scoped_client.set(resolve)
        try:
            return self.get_response(request)
        finally:
            api.scoped_client.reset(token)
