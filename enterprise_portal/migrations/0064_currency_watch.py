from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0063_machine_processes"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="CurrencyWatch",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("market", models.CharField(max_length=2)),
                ("direction", models.CharField(max_length=5)),
                ("target", models.DecimalField(max_digits=18, decimal_places=6, null=True)),
                ("revision", models.PositiveIntegerField(default=1)),
                ("owner", models.ForeignKey(on_delete=models.PROTECT, to=settings.AUTH_USER_MODEL)),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("owner", "market"), name="tl_watch_owner_market")
            ]},
        ),
    ]
