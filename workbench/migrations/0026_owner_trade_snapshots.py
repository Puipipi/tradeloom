import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

import workbench.models


class Migration(migrations.Migration):
    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("workbench", "0025_owner_sku_catalog"),
    ]

    operations = [
        migrations.CreateModel(
            name="OwnerTradeRun",
            fields=[
                ("id", models.CharField(default=workbench.models.hex_uuid, editable=False, max_length=32,
                                         primary_key=True, serialize=False)),
                ("markets", models.JSONField(default=list)),
                ("sku_ids", models.JSONField(default=list)),
                ("hs6_list", models.JSONField(default=list)),
                ("years", models.JSONField(default=list)),
                ("cursor", models.PositiveIntegerField(default=0)),
                ("requested", models.PositiveIntegerField(default=0)),
                ("fetched", models.PositiveIntegerField(default=0)),
                ("observations", models.PositiveIntegerField(default=0)),
                ("failed", models.JSONField(blank=True, default=list)),
                ("empty", models.JSONField(blank=True, default=list)),
                ("status", models.CharField(default="running", max_length=16)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                              related_name="trade_runs", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "ordering": ["-created_at", "-id"],
                "indexes": [models.Index(fields=["owner", "-created_at"], name="owner_trade_run_recent")],
            },
        ),
        migrations.CreateModel(
            name="OwnerTradeSnapshot",
            fields=[
                ("id", models.CharField(default=workbench.models.hex_uuid, editable=False, max_length=32,
                                         primary_key=True, serialize=False)),
                ("hs6", models.CharField(max_length=6)),
                ("reporter_code", models.PositiveIntegerField()),
                ("reporter_name", models.CharField(blank=True, default="", max_length=80)),
                ("partner_code", models.PositiveIntegerField(default=0)),
                ("partner_name", models.CharField(blank=True, default="", max_length=80)),
                ("flow", models.CharField(default="M", max_length=2)),
                ("period", models.PositiveIntegerField()),
                ("primary_value", models.DecimalField(blank=True, decimal_places=2, max_digits=26, null=True)),
                ("net_wgt", models.DecimalField(blank=True, decimal_places=3, max_digits=26, null=True)),
                ("qty", models.DecimalField(blank=True, decimal_places=3, max_digits=26, null=True)),
                ("qty_unit", models.CharField(blank=True, default="", max_length=16)),
                ("source", models.CharField(default="UN Comtrade", max_length=32)),
                ("fetched_at", models.DateTimeField(auto_now_add=True)),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                              related_name="trade_snapshots", to=settings.AUTH_USER_MODEL)),
                ("run", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                            related_name="snapshots", to="workbench.ownertraderun")),
            ],
            options={"ordering": ["hs6", "period", "reporter_code", "partner_code"]},
        ),
        migrations.AddIndex(
            model_name="ownertradesnapshot",
            index=models.Index(fields=["owner", "hs6", "period"], name="owner_trade_hs_period"),
        ),
        migrations.AddIndex(
            model_name="ownertradesnapshot",
            index=models.Index(fields=["owner", "period"], name="owner_trade_period"),
        ),
        migrations.AddConstraint(
            model_name="ownertradesnapshot",
            constraint=models.UniqueConstraint(
                fields=("owner", "run", "hs6", "reporter_code", "partner_code", "flow", "period"),
                name="owner_trd_run_obs_unique",
            ),
        ),
    ]
