from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0008_merge_email_binding_and_workbook_import")]

    operations = [
        migrations.AddField(
            model_name="emailbindingchallenge", name="verified_email",
            field=models.EmailField(blank=True, default="", max_length=254),
        ),
        migrations.CreateModel(
            name="FirstAdminChallenge",
            fields=[
                ("id", models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False)),
                ("username", models.CharField(max_length=150)),
                ("email", models.EmailField(max_length=254)),
                ("token", models.CharField(max_length=64)),
                ("code_digest", models.CharField(max_length=64)),
                ("expires_at", models.DateTimeField()),
                ("last_sent_at", models.DateTimeField()),
                ("window_started_at", models.DateTimeField()),
                ("sends_in_window", models.PositiveSmallIntegerField()),
                ("attempts_left", models.PositiveSmallIntegerField()),
            ],
        ),
    ]
