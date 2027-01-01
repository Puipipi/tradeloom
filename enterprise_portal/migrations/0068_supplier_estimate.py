import uuid

from django.db import migrations, models


def protect_estimates(apps, schema_editor):
    from django.db.migrations.exceptions import IrreversibleError
    model = apps.get_model("enterprise_portal", "OwnerSupplierEstimate")
    if model.objects.using(schema_editor.connection.alias).exists():
        raise IrreversibleError("仍有反推报价记录，不能删除归档表。")


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0067_supplier_profile_dates")]
    operations = [
        migrations.CreateModel(
            name="OwnerSupplierEstimate",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
                ("sourcing", models.ForeignKey(on_delete=models.PROTECT, related_name="estimates",
                                               to="enterprise_portal.ownerquotesourcing")),
                ("request_key", models.CharField(max_length=32)),
                ("terms", models.JSONField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "ordering": ["created_at", "id"],
                "constraints": [models.UniqueConstraint(fields=["sourcing", "request_key"],
                                                        name="supplier_estimate_request_uniq")],
            },
        ),
        migrations.RunPython(migrations.RunPython.noop, protect_estimates),
    ]
