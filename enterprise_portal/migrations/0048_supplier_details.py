from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0047_order_attachment")]
    operations = [
        migrations.CreateModel(name="SupplierDetails", fields=[
            ("contact", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True,
                related_name="supplier", serialize=False, to="enterprise_portal.tradecontact")),
            ("person", models.CharField(blank=True, max_length=80)),
            ("reach", models.CharField(blank=True, max_length=160)),
            ("address", models.CharField(blank=True, max_length=250)),
            ("registration", models.CharField(blank=True, max_length=80)),
            ("settlement", models.CharField(blank=True, max_length=240)),
        ]),
        migrations.CreateModel(name="SupplyItem", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("material", models.CharField(db_index=True, max_length=96)),
            ("primary", models.BooleanField()),
            ("contact", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="supplies",
                to="enterprise_portal.tradecontact")),
        ], options={"constraints": [
            models.UniqueConstraint(fields=("contact", "material"), name="trade_supply_per_contact")]}),
    ]
