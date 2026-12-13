from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0035_owner_sitemap_delivery"),
        ("workbench", "0028_owner_sku_period_cost"),
    ]

    operations = [
        migrations.AddField(
            model_name="ownermarkettrialoutcome",
            name="customer_event",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="owner_market_trial_outcomes",
                                    to="workbench.customerevent"),
        ),
        migrations.AddField(
            model_name="ownermarkettrialoutcome",
            name="source_reference",
            field=models.JSONField(blank=True, null=True),
        ),
        migrations.AddConstraint(
            model_name="ownermarkettrialoutcome",
            constraint=models.UniqueConstraint(condition=models.Q(customer_event__isnull=False),
                                               fields=("owner", "trial", "customer_event"),
                                               name="owner_market_event_trial_uniq"),
        ),
    ]
