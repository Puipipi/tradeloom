from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def preserve_records(apps, schema_editor):
    alias = schema_editor.connection.alias
    entries = apps.get_model("enterprise_portal", "PurchaseReturn").objects.using(alias)
    history = apps.get_model("enterprise_portal", "PurchaseAgreementRecord").objects.using(alias)
    if history.exists() or entries.exclude(start_basis="confirmed", confidentiality_scope="").exists():
        raise IrreversibleError("存在回签约定或版本记录，不可丢弃。")


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0068_supplier_estimate")]
    operations = [
        migrations.AddField("purchasereturn", "start_basis", models.CharField(max_length=12, default="confirmed")),
        migrations.AddField("purchasereturn", "confidentiality_scope", models.CharField(max_length=16, blank=True)),
        migrations.CreateModel(
            name="PurchaseAgreementRecord",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("revision", models.PositiveIntegerField()),
                ("event", models.CharField(max_length=12)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField(auto_now_add=True)),
                ("record", models.ForeignKey(on_delete=models.PROTECT, related_name="agreements",
                                             to="enterprise_portal.purchasereturn")),
            ],
            options={
                "ordering": ["-revision"],
                "constraints": [models.UniqueConstraint(fields=["record", "revision"],
                                                        name="purchase_agreement_revision")],
            },
        ),
        migrations.RunPython(migrations.RunPython.noop, preserve_records),
    ]
