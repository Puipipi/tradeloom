import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("enterprise_portal", "0021_business_quote_draft"),
        ("workbench", "0026_owner_trade_snapshots"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="OwnerCustomerEvidenceReview",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("source_sha256", models.CharField(max_length=64)),
                ("source_row_refs", models.JSONField()),
                ("reviewed_fields", models.JSONField(default=list)),
                ("unsupported_fields", models.JSONField(default=list)),
                ("assessment", models.CharField(choices=[
                    ("unknown", "信息不足"), ("needs_information", "需要补充信息"),
                    ("quote_ready", "可准备本次报价"), ("stop_quote", "停止本次报价"),
                ], max_length=24)),
                ("note", models.TextField(blank=True, default="")),
                ("revision", models.PositiveIntegerField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("customer", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                    related_name="owner_evidence_reviews", to="workbench.customer")),
                ("event", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                    related_name="owner_evidence_reviews", to="workbench.customerevent")),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                    related_name="customer_evidence_reviews", to=settings.AUTH_USER_MODEL)),
                ("source_candidate", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                    related_name="owner_evidence_reviews", to="workbench.intakecandidate")),
                ("source_mapping", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                    related_name="customer_evidence_reviews", to="enterprise_portal.workbookfieldmapping")),
                ("source_snapshot", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                    related_name="owner_evidence_reviews", to="workbench.workbooksnapshot")),
                ("workbook", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                    related_name="customer_evidence_reviews", to="enterprise_portal.workbookimport")),
            ],
            options={"ordering": ["-created_at", "id"]},
        ),
        migrations.AddConstraint(
            model_name="ownercustomerevidencereview",
            constraint=models.UniqueConstraint(fields=("owner", "event", "revision"),
                name="owner_customer_evidence_revision_uniq"),
        ),
        migrations.AddIndex(
            model_name="ownercustomerevidencereview",
            index=models.Index(fields=["owner", "customer", "-created_at"], name="owner_cust_evidence_recent"),
        ),
    ]
