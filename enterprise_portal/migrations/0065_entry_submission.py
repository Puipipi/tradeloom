from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0064_currency_watch")]
    operations = [
        migrations.AddField(
            model_name="enterpriseentry",
            name="submission_id",
            field=models.UUIDField(editable=False, null=True),
        ),
        migrations.AddConstraint(
            model_name="enterpriseentry",
            constraint=models.UniqueConstraint(
                fields=["created_by", "submission_id"], condition=models.Q(submission_id__isnull=False),
                name="entry_writer_submission_uniq",
            ),
        ),
    ]
