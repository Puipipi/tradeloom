import uuid

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0036_market_trial_customer_event"),
        ("workbench", "0030_owner_sku_export_rebate"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="OwnerInquiryAssessment",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("request_key", models.UUIDField()),
                ("source_binding", models.JSONField()),
                ("result", models.JSONField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("event", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                    related_name="saved_inquiry_assessments", to="workbench.customerevent")),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                    related_name="saved_inquiry_assessments", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "indexes": [models.Index(fields=["owner", "event", "-created_at"], name="owner_inquiry_assess_recent")],
                "constraints": [models.UniqueConstraint(fields=("owner", "request_key"), name="owner_inquiry_assessment_key")],
            },
        ),
    ]
