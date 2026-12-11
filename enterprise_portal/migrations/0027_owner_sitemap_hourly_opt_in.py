from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0026_enterpriseownermailboxmonitor"),
    ]

    operations = [
        migrations.AddField(
            model_name="enterpriseownersitemapmonitor",
            name="automatic_checks_enabled",
            field=models.BooleanField(default=False),
        ),
    ]
