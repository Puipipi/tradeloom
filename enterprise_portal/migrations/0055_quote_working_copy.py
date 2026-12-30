from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0054_route_sample_history"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="QuoteWorkingCopy",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key", models.CharField(max_length=32)),
                ("base_revision", models.PositiveBigIntegerField(default=0)),
                ("version", models.PositiveBigIntegerField(default=1)),
                ("fields", models.JSONField()),
                ("touched", models.DateTimeField(auto_now=True)),
                ("draft", models.ForeignKey(null=True, on_delete=models.CASCADE, to="enterprise_portal.businessquotedraft")),
                ("owner", models.ForeignKey(on_delete=models.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=("owner", "key"), name="quote_work_owner_key_uniq"),
            ]},
        ),
    ]
