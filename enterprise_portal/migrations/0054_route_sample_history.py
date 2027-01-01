from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal","0053_buyer_route")]
    operations = [
        migrations.AddField(model_name="buyerroute",name="sample_history",field=models.JSONField(default=list)),
    ]
