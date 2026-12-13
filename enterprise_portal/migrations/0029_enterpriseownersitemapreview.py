import django.db.models.deletion
from django.db import migrations, models

import workbench.models


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0028_ownercustomerinquiryfollowup"),
    ]

    operations = [
        migrations.CreateModel(
            name="EnterpriseOwnerSitemapReview",
            fields=[
                ("id", models.CharField(default=workbench.models.hex_uuid, editable=False,
                                         max_length=32, primary_key=True, serialize=False)),
                ("disposition", models.CharField(choices=[("reviewed", "reviewed"), ("dismissed", "dismissed")],
                                                 max_length=16)),
                ("recorded_at", models.DateTimeField(auto_now_add=True)),
                ("event", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE,
                                               related_name="owner_review",
                                               to="enterprise_portal.enterpriseownersitemapchangeevent")),
            ],
            options={"abstract": False},
        ),
    ]
