from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0055_quote_working_copy")]
    operations = [
        migrations.AddField(model_name="websitenotice", name="previous_text",
                            field=models.CharField(max_length=500, blank=True, default="")),
        migrations.AddField(model_name="websitenotice", name="previous_revision",
                            field=models.PositiveIntegerField(default=0)),
    ]
