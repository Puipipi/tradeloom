from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0030_owner_supplier_quote_sourcing")]

    operations = [
        migrations.AddField(
            model_name="ownermarkettrial",
            name="basis",
            field=models.JSONField(blank=True, null=True),
        ),
    ]
