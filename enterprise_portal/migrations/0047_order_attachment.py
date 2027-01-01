from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0046_purchase_workdays")]
    operations = [
        migrations.CreateModel(name="OrderAttachment", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("step", models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="original",
                                          to="enterprise_portal.tradestep")),
            ("content", models.BinaryField()),
        ]),
    ]
