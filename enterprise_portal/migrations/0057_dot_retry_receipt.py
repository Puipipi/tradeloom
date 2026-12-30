from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0056_previous_notice")]
    operations = [
        migrations.AddField(
            model_name="dotrun", name="retry_receipt",
            field=models.CharField(max_length=32, unique=True, null=True, editable=False),
        ),
    ]
