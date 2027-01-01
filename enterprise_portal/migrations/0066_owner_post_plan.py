from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0065_entry_submission"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="OwnerPostPlan",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("sku_id", models.CharField(max_length=32)),
                ("source_stamp", models.CharField(max_length=64)),
                ("inputs", models.JSONField()),
                ("plan", models.JSONField()),
                ("revision", models.PositiveIntegerField(default=1)),
                ("updated", models.DateTimeField(auto_now=True)),
                ("owner", models.ForeignKey(on_delete=models.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("owner", "sku_id"), name="owner_post_plan_unique"),
            ]},
        ),
    ]
