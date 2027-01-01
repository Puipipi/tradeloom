from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0073_x1236_m903"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="OwnerProspectBudget",
            fields=[
                ("owner", models.OneToOneField(on_delete=models.CASCADE, primary_key=True,
                                               serialize=False, to=settings.AUTH_USER_MODEL)),
                ("mode", models.CharField(max_length=12)),
                ("estimates", models.JSONField(default=dict)),
                ("revision", models.PositiveIntegerField(default=1)),
                ("updated", models.DateTimeField(auto_now=True)),
            ],
        ),
    ]
