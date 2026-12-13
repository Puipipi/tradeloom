from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [("enterprise_portal", "0019_workbook_candidate_links")]

    operations = [
        migrations.AddField(
            model_name="workbookrequirementrevision",
            name="delegated_fields",
            field=models.JSONField(blank=True, default=dict),
        ),
    ]
