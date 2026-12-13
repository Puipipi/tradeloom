from django.db import migrations, models
from workbench.migrations._legacy_prospect_schema import AddProspectSite


class Migration(migrations.Migration):
    dependencies = [("workbench", "0022_prospect_discovery")]
    operations = [
        AddProspectSite(model_name="prospectsearch", name="site", field=models.JSONField(default=dict))
    ]
