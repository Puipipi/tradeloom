from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("workbench", "0031_prospectsearch_market_trial"),
    ]

    operations = [
        migrations.CreateModel(
            name="OwnerSkuMarketRate",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("market", models.CharField(max_length=2)),
                ("hs_code", models.CharField(blank=True, default="", max_length=12)),
                ("rate", models.DecimalField(decimal_places=6, max_digits=18)),
                ("source", models.CharField(max_length=80)),
                ("observed", models.DateField()),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                              related_name="sku_market_rates", to=settings.AUTH_USER_MODEL)),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("owner", "market", "hs_code"), name="uniq_owner_sku_market_rate"),
            ]},
        ),
    ]
