import uuid

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0027_owner_sitemap_hourly_opt_in"),
    ]

    operations = [
        migrations.CreateModel(
            name="OwnerCustomerInquiryFollowup",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("reminder_text", models.CharField(max_length=500)),
                ("due_on", models.DateField(blank=True, null=True)),
                ("status", models.CharField(
                    choices=[("open", "待跟进"), ("completed", "已完成"), ("dismissed", "已放弃")],
                    default="open", max_length=16,
                )),
                ("decided_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("review", models.OneToOneField(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="internal_followup",
                    to="enterprise_portal.ownercustomerevidencereview",
                )),
            ],
            options={"ordering": ["due_on", "created_at", "id"]},
        ),
    ]
