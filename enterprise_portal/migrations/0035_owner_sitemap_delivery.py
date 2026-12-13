from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0034_owner_sitemap_review_task"),
    ]

    operations = [
        migrations.CreateModel(
            name="OwnerSitemapDelivery",
            fields=[
                ("status", models.CharField(choices=[
                    ("ready", "可发送"), ("sending", "等待本地工作台确认"),
                    ("queued", "本地工作台已确认入队"), ("unconfirmed", "结果未确认"),
                    ("not_sent", "本地工作台确认未发送"),
                ], default="ready", max_length=16)),
                ("attempt_id", models.CharField(blank=True, default="", max_length=32)),
                ("session_salt", models.CharField(blank=True, default="", max_length=32)),
                ("session_digest", models.CharField(blank=True, default="", max_length=64)),
                ("claimed_at", models.DateTimeField(blank=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("task", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE,
                                               primary_key=True, related_name="delivery",
                                               serialize=False,
                                               to="enterprise_portal.ownersitemapreviewtask")),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(condition=models.Q(status__in=[
                        "ready", "sending", "queued", "unconfirmed", "not_sent",
                    ]), name="owner_sitemap_delivery_status_valid"),
                    models.CheckConstraint(condition=(
                        models.Q(attempt_id="", session_salt="", session_digest="",
                                 claimed_at__isnull=True, status="ready")
                        | models.Q(attempt_id__gt="", session_salt__gt="", session_digest__gt="",
                                   claimed_at__isnull=False,
                                   status__in=["sending", "queued", "unconfirmed", "not_sent"])
                    ), name="owner_sitemap_delivery_attempt_consistent"),
                ],
            },
        ),
    ]
