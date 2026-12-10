from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion

import workbench.models


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0021_business_quote_draft"),
        ("workbench", "0026_owner_trade_snapshots"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="OwnerQuoteErpDraftLink",
            fields=[
                ("id", models.CharField(default=workbench.models.hex_uuid, editable=False, max_length=32,
                                        primary_key=True, serialize=False)),
                ("tier_key", models.CharField(max_length=64)),
                ("mapping", models.JSONField()),
                ("idempotency_key", models.CharField(max_length=200, unique=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("operation", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                                 related_name="owner_quote_links", to="workbench.erpnextdraftoperation")),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                             related_name="owner_quote_erp_draft_links", to=settings.AUTH_USER_MODEL)),
                ("revision", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                                related_name="erp_draft_links", to="enterprise_portal.businessquoterevision")),
            ],
            options={"ordering": ["created_at", "id"]},
        ),
        migrations.AddConstraint(
            model_name="ownerquoteerpdraftlink",
            constraint=models.UniqueConstraint(fields=("owner", "revision", "tier_key"),
                                               name="owner_quote_erp_revision_tier_uniq"),
        ),
    ]
