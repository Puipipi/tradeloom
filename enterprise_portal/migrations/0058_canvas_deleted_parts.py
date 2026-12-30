from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0057_dot_retry_receipt")]
    operations = [
        migrations.AddField(
            model_name="portablecanvas", name="deleted_parts",
            field=models.JSONField(null=True, editable=False),
        ),
    ]
