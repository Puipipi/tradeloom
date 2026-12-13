import uuid

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ("enterprise_portal", "0020_requirement_line_delegation"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="BusinessQuoteDraft",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("create_request_key", models.CharField(max_length=64)),
                ("create_payload_digest", models.CharField(max_length=64)),
                ("latest_revision", models.PositiveBigIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                             related_name="business_quote_drafts", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-updated_at", "id"]},
        ),
        migrations.CreateModel(
            name="BusinessQuoteRevision",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("revision", models.PositiveBigIntegerField()),
                ("request_key", models.CharField(max_length=64)),
                ("payload_digest", models.CharField(max_length=64)),
                ("snapshot", models.JSONField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("draft", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                             related_name="revisions", to="enterprise_portal.businessquotedraft")),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                             related_name="business_quote_revisions", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["revision"]},
        ),
        migrations.AddConstraint(
            model_name="businessquotedraft",
            constraint=models.UniqueConstraint(fields=("owner", "create_request_key"), name="biz_quote_owner_create_key_uniq"),
        ),
        migrations.AddConstraint(
            model_name="businessquoterevision",
            constraint=models.UniqueConstraint(fields=("draft", "revision"), name="biz_quote_revision_number_uniq"),
        ),
        migrations.AddConstraint(
            model_name="businessquoterevision",
            constraint=models.UniqueConstraint(fields=("draft", "request_key"), name="biz_quote_revision_request_uniq"),
        ),
    ]
