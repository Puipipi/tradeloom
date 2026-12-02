from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("workbench", "0021_prospect_discovery")]
    operations = [
        migrations.AddField(model_name="prospectsearch", name="site", field=models.JSONField(default=dict))
    ]
