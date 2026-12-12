from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("workbench", "0029_erpnext_draft_owner_scope"),
    ]

    operations = [
        migrations.AddField(
            model_name="ownerskucostentry",
            name="export_rebate_basis_cny",
            field=models.DecimalField(blank=True, decimal_places=6, max_digits=18, null=True),
        ),
        migrations.AddField(
            model_name="ownerskucostentry",
            name="export_rebate_rate",
            field=models.DecimalField(blank=True, decimal_places=6, max_digits=18, null=True),
        ),
    ]
