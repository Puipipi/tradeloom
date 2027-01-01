from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0066_owner_post_plan")]
    operations = [
        migrations.AddField("supplierdetails", "channel", models.CharField(max_length=24, blank=True)),
        migrations.AddField("supplierdetails", "license_until", models.DateField(null=True, blank=True)),
        migrations.AddField("supplierdetails", "qualification", models.CharField(max_length=180, blank=True)),
        migrations.AddField("supplierdetails", "qualification_until", models.DateField(null=True, blank=True)),
        migrations.AddField("supplierdetails", "availability", models.CharField(max_length=240, blank=True)),
    ]
