"""ERPNext evidence is separate from the immutable native trade history."""
from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone
from workbench.models import AppendOnlyModel


class ErpConnection(models.Model):
    owner = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.PROTECT)
    # Pin both the server origin and the logical database identity. Changing either must not
    # silently expose an existing order to another company or to a restored test server.
    origin = models.CharField(max_length=300)
    instance = models.CharField(max_length=128)
    company = models.CharField(max_length=160)
    currency = models.CharField(max_length=8)
    protected = models.BinaryField(blank=True, default=bytes)
    enabled = models.BooleanField(default=True)
    mappings = models.JSONField(default=dict)
    revision = models.PositiveIntegerField(default=1)
    updated = models.DateTimeField(auto_now=True)
    checked = models.DateTimeField(null=True)

    class Meta:
        default_permissions = ()
        constraints = [models.UniqueConstraint(fields=['origin', 'company'], name='erp_1_company_per_owner')]


class ErpOrder(models.Model):
    """Transactional queue. A native save enqueues a revision without depending on a live network."""
    order = models.OneToOneField('enterprise_portal.TradeOrder', primary_key=True, on_delete=models.PROTECT,
                                 related_name='erp_tracking')
    connection = models.ForeignKey(ErpConnection, on_delete=models.PROTECT)
    parameters = models.JSONField(default=dict)
    pending = models.BooleanField(default=True)
    version = models.PositiveIntegerField(default=1)
    updated = models.DateTimeField(default=timezone.now)
    checked = models.DateTimeField(null=True)
    error = models.CharField(max_length=300, blank=True)
    retry_after = models.DateTimeField(null=True)
    attempts = models.PositiveIntegerField(default=0)

    class Meta:
        default_permissions = ()
        indexes = [models.Index(fields=['connection','pending','updated'], name='erp_queue_owner')]


class ErpDocument(models.Model):
    """One effect per business event. A reservation survives timeouts and process crashes."""
    tracking = models.ForeignKey(ErpOrder, on_delete=models.PROTECT, related_name='documents')
    key = models.CharField(max_length=120)
    origin = models.CharField(max_length=300)
    source = models.ForeignKey('enterprise_portal.TradeStep', on_delete=models.PROTECT)
    doctype = models.CharField(max_length=50)
    label = models.CharField(max_length=200)
    digest = models.CharField(max_length=64)
    payload = models.JSONField()
    name = models.CharField(max_length=255, blank=True)
    modified = models.CharField(max_length=80, blank=True)
    docstatus = models.SmallIntegerField(null=True)
    current = models.JSONField(default=dict)
    state = models.CharField(max_length=20)
    note = models.CharField(max_length=600, blank=True)
    revision = models.PositiveIntegerField(default=1)
    checked = models.DateTimeField(null=True)
    updated = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=['tracking','key'], name='erp_one_per_step_effect'),
            models.UniqueConstraint(fields=['origin','doctype','name'], condition=~Q(name=''),
                                    name='erp_no_duplicate_remote'),
        ]


class ErpAudit(AppendOnlyModel):
    connection = models.ForeignKey(ErpConnection, on_delete=models.PROTECT)
    order = models.ForeignKey('enterprise_portal.TradeOrder', null=True, on_delete=models.PROTECT)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.PROTECT)
    key = models.CharField(max_length=120, blank=True)
    event = models.CharField(max_length=40)
    evidence = models.JSONField(default=dict)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        default_permissions = ()
        ordering = ['-pk']


def enqueue(sender, instance, created, raw, using, **kwargs):
    if raw or not created:
        return
    # Ordinary native work remains available when no connector is installed.
    if instance.kind not in {'design', 'contract', 'invoice_info', 'material', 'review', 'stock',
                             'payment', 'settle', 'undo', 'finance_review', 'erp_reconcile',
                             'erp_issue', 'erp_bom', 'erp_pmc', 'plan', 'report', 'quality',
                             'pack', 'ship', 'payable', 'claim', 'complaint', 'release'}:
        return
    owner_id = instance.order.owner_id
    if not ErpConnection.objects.using(using).filter(owner_id=owner_id).exists():
        return
    queue = ErpOrder.objects.using(using)
    rec, new = queue.get_or_create(order_id=instance.order_id, defaults={'connection_id':owner_id})
    if not new:
        queue.filter(pk=rec.pk,connection_id=owner_id).update(pending=True, version=models.F('version')+1,
            updated=timezone.now(),attempts=0,retry_after=None)
