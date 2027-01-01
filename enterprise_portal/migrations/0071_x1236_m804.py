from django.conf import settings
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def preserve_history(apps, schema_editor):
    events = apps.get_model("enterprise_portal", "ComplianceMilestoneEvent")
    if events.objects.using(schema_editor.connection.alias).exists():
        raise IrreversibleError("已有工商财税事项记录，不可删除办理历史。")


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0070_staff_review"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="ComplianceMilestoneEvent",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("revision", models.PositiveIntegerField()),
                ("event", models.CharField(max_length=12)),
                ("recorded_at", models.DateTimeField(auto_now_add=True)),
                ("snapshot", models.JSONField()),
                ("note", models.CharField(blank=True, max_length=600)),
                ("actor", models.ForeignKey(null=True, on_delete=models.PROTECT, to=settings.AUTH_USER_MODEL)),
                ("milestone", models.ForeignKey(on_delete=models.PROTECT, related_name="compliance_events",
                                                to="enterprise_portal.companymilestone")),
            ],
            options={
                "ordering": ["-revision"],
                "constraints": [models.UniqueConstraint(fields=["milestone", "revision"],
                                                        name="tl_compliance_revision")],
            },
        ),
        migrations.RunPython(migrations.RunPython.noop, preserve_history),
    ]
