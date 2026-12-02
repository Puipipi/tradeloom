from django.db import models
from workbench.models import Customer, hex_uuid


class MarketTrial(models.Model):
    id = models.CharField(primary_key=True, max_length=32, default=hex_uuid, editable=False)
    owner = models.CharField(max_length=200, db_index=True)
    country = models.CharField(max_length=2)
    cohort = models.CharField(max_length=120)
    snapshot = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)


class MarketOutcome(models.Model):
    trial = models.ForeignKey(MarketTrial, related_name="outcomes", on_delete=models.PROTECT)
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT)
    sku = models.CharField(max_length=120)
    stage = models.CharField(max_length=20)
    occurred_on = models.DateField()
    evidence = models.CharField(max_length=500)
    reason = models.CharField(blank=True, max_length=250)
    source_type = models.CharField(max_length=32)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=["trial", "customer", "sku", "stage", "occurred_on", "evidence"],
            name="market_outcome_evidence_once",
        )]


class MarketHandoff(models.Model):
    trial = models.ForeignKey(MarketTrial, related_name="handoffs", on_delete=models.PROTECT)
    sku = models.CharField(max_length=120)
    search_key = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["trial", "sku"], name="market_handoff_once")]
