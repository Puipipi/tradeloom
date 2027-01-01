import uuid

from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0071_x1236_m804"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="WorkflowToolRun",
            fields=[
                ("id", models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False, serialize=False)),
                ("owner", models.ForeignKey(on_delete=models.CASCADE, to=settings.AUTH_USER_MODEL)),
                ("planner", models.CharField(max_length=12)),
                ("tools", models.JSONField()),
                ("results", models.JSONField(default=list)),
                ("status", models.CharField(max_length=12, default="running")),
                ("created", models.DateTimeField(auto_now_add=True)),
            ],
            options={"indexes": [models.Index(fields=["owner", "-created"], name="workflow_tools_recent")]},
        ),
    ]
