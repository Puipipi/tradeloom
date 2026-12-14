import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0039_owner_inquiry_assessment"),
        ("workbench", "0030_owner_sku_export_rebate"),
    ]

    operations = [
        migrations.AddField(
            model_name="prospectsearch",
            name="market_trial",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="prospect_searches", to="enterprise_portal.ownermarkettrial"),
        ),
    ]
