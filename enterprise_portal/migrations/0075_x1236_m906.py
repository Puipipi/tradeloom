from django.conf import settings
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError


def protect_settings(apps, schema_editor):
    phase = apps.get_model("enterprise_portal", "TradeEnablement")
    if phase.objects.using(schema_editor.connection.alias).exists():
        raise IrreversibleError("已有业务启用设置，不能删除后默认开放全部环节。")


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0074_x1236_m905"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="TradeEnablement",
            fields=[
                ("owner", models.OneToOneField(
                    on_delete=models.CASCADE, primary_key=True, related_name="trade_phase",
                    serialize=False, to=settings.AUTH_USER_MODEL)),
                ("mode", models.CharField(max_length=10, choices=[
                    ("both", "销售与生产"), ("sales", "仅销售"), ("production", "仅生产")], default="both")),
                ("revision", models.PositiveIntegerField(default=0)),
            ],
            options={"default_permissions": (), "constraints": [
                models.CheckConstraint(condition=models.Q(mode__in=("both", "sales", "production")),
                                       name="trade_enabled_domain")]},
        ),
        migrations.RunPython(migrations.RunPython.noop, protect_settings),
    ]
