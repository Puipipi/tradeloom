from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0062_workshop_sample_image")]
    operations = [
        migrations.AddField(
            model_name="workshopmachine",
            name="supported_processes",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="workshopmachine",
            name="excluded_processes",
            field=models.TextField(blank=True, default=""),
        ),
    ]
