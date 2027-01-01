from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def preserve_replies(apps, schema_editor):
    replies = apps.get_model("enterprise_portal", "InquiryReply").objects.using(schema_editor.connection.alias)
    if replies.exists():
        raise IrreversibleError("已有询盘回复草稿或人工交接记录，不可丢弃。")


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0075_x1236_m906")]
    operations = [
        migrations.CreateModel(
            name="InquiryReply",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("source_key", models.CharField(max_length=64)),
                ("revision", models.PositiveIntegerField(default=0)),
                ("body", models.TextField(blank=True)),
                ("filename", models.CharField(blank=True, max_length=160)),
                ("content", models.BinaryField(blank=True, default=bytes)),
                ("sha256", models.CharField(blank=True, max_length=64)),
                ("size", models.PositiveIntegerField(default=0)),
                ("message_id", models.UUIDField(null=True, unique=True)),
                ("submitted_at", models.DateTimeField(null=True)),
                ("handoff_reference", models.CharField(blank=True, max_length=180)),
                ("handed_off_at", models.DateTimeField(null=True)),
                ("profile", models.ForeignKey(on_delete=models.PROTECT, to="enterprise_portal.ownercustomerprofile")),
            ],
            options={
                "constraints": [models.UniqueConstraint(fields=("profile", "source_key"),
                                                        name="unique_profile_inquiry_reply")],
            },
        ),
        migrations.RunPython(migrations.RunPython.noop, preserve_replies),
    ]
