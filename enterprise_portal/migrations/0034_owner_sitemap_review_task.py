from django.db import migrations, models
import django.db.models.deletion

import enterprise_portal.models


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0033_ownercustomerfollowupprediction_and_more"),
    ]

    operations = [
        migrations.CreateModel(
            name="OwnerSitemapReviewTask",
            fields=[
                ("id", models.CharField(default=enterprise_portal.models.hex_uuid, editable=False,
                                         max_length=32, primary_key=True, serialize=False)),
                ("status", models.CharField(choices=[("pending", "待手动复核"), ("completed", "已完成")],
                                             default="pending", max_length=16)),
                ("completion_note", models.CharField(blank=True, default="", max_length=500)),
                ("accepted_at", models.DateTimeField(auto_now_add=True)),
                ("completed_at", models.DateTimeField(blank=True, null=True)),
                ("event", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE,
                                               related_name="review_task",
                                               to="enterprise_portal.enterpriseownersitemapchangeevent")),
            ],
            options={
                "ordering": ["-accepted_at", "id"],
                "indexes": [models.Index(fields=["status", "accepted_at"], name="owner_sitemap_task_idx")],
                "constraints": [models.CheckConstraint(
                    condition=(models.Q(status="pending", completed_at__isnull=True, completion_note="")
                               | models.Q(status="completed", completed_at__isnull=False)),
                    name="owner_sitemap_task_completion_consistent",
                )],
            },
        ),
    ]
