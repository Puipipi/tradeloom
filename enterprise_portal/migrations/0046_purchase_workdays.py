from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0045_company_dates_and_purchase_receipts")]

    operations = [
        migrations.AddField(model_name="purchasereturn", name="days_off",
                            field=models.TextField(blank=True, max_length=2000, default=""), preserve_default=False),
        migrations.AddField(model_name="purchasereturn", name="days_on",
                            field=models.TextField(blank=True, max_length=2000, default=""), preserve_default=False),
    ]
