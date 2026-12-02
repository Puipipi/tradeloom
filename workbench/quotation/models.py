from django.db import models

from workbench.models import AppendOnlyModel, Customer, hex_uuid


class Quotation(models.Model):
    id = models.CharField(primary_key=True, max_length=32, default=hex_uuid, editable=False)
    owner = models.CharField(max_length=150, db_index=True)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)


class QuoteRevision(AppendOnlyModel):
    quote = models.ForeignKey(Quotation, related_name="revisions", on_delete=models.PROTECT)
    number = models.PositiveIntegerField()
    action = models.CharField(max_length=20)
    reason = models.TextField()
    actor = models.CharField(max_length=150)
    snapshot = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["quote", "number"], name="uniq_quote_revision")]
        ordering = ["number"]
