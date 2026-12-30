from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0042_owner_customer_profile")]
    operations = [
        migrations.AddField("tradeorder", "carton_limit", models.DecimalField(
            max_digits=15, decimal_places=6, null=True, blank=True)),
        migrations.AddField("tradeorder", "quote_revision", models.ForeignKey(
            to="enterprise_portal.businessquoterevision", on_delete=models.PROTECT, null=True, blank=True)),
        migrations.AddField("tradeorder", "quote_tier", models.PositiveSmallIntegerField(null=True, blank=True)),
    ]
