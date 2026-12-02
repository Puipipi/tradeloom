import uuid

from django.db import migrations, models


def initialize_company(apps, schema_editor):
    identity = apps.get_model("enterprise_portal", "CompanyIdentity")
    identity.objects.using(schema_editor.connection.alias).get_or_create(id=1)


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal", "0009_firstadminchallenge")]

    operations = [
        migrations.CreateModel(
            name="CompanyIdentity",
            fields=[
                ("id", models.PositiveSmallIntegerField(default=1, editable=False, primary_key=True, serialize=False)),
                ("company_id", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("company_name", models.CharField(default="织贸企业工作台", max_length=80)),
            ],
            options={
                "constraints": [
                    models.CheckConstraint(condition=models.Q(id=1), name="enterprise_company_singleton"),
                ],
            },
        ),
        migrations.RunPython(initialize_company, migrations.RunPython.noop),
    ]
