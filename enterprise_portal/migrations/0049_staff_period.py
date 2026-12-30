from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0048_supplier_details")]
    operations = [
        migrations.CreateModel(name="StaffPeriod", fields=[
            ("contact", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True,
                related_name="period", serialize=False, to="enterprise_portal.tradecontact")),
            ("employment", models.CharField(blank=True, max_length=16)),
            ("first_day", models.DateField(blank=True, null=True)),
            ("last_day", models.DateField(blank=True, null=True)),
        ]),
    ]
