from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def preserve_records(apps, schema_editor):
    rows = apps.get_model("enterprise_portal", "StaffReview").objects.using(schema_editor.connection.alias)
    if rows.exists():
        raise IrreversibleError("已有人事变动或技能复核记录，不可丢弃。")


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0069_signed_return")]
    operations = [
        migrations.CreateModel(
            name="StaffReview",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("revision", models.PositiveIntegerField()),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField(auto_now_add=True)),
                ("contact", models.ForeignKey(on_delete=models.PROTECT, related_name="staff_reviews",
                                              to="enterprise_portal.tradecontact")),
            ],
            options={
                "ordering": ["-revision"],
                "constraints": [models.UniqueConstraint(fields=["contact", "revision"], name="staff_review_revision")],
            },
        ),
        migrations.RunPython(migrations.RunPython.noop, preserve_records),
    ]
