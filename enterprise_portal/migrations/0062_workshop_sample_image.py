import uuid

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0061_machine_outage")]
    operations = [
        migrations.CreateModel(
            name="WorkshopSampleImage",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
                ("item", models.CharField(max_length=120)),
                ("preview", models.BinaryField()),
                ("order", models.ForeignKey(on_delete=models.CASCADE, related_name="+", to="enterprise_portal.tradeorder")),
                ("seal", models.ForeignKey(on_delete=models.CASCADE, related_name="+", to="enterprise_portal.tradestep")),
                ("review", models.ForeignKey(on_delete=models.CASCADE, related_name="+", to="enterprise_portal.tradestep")),
            ],
            options={
                "default_permissions": (),
                "constraints": [models.UniqueConstraint(fields=["order", "item"], name="tl_workshop_sample_item")],
            },
        ),
    ]
