import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models.functions import Lower

import workbench.models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("workbench", "0024_owner_product_variants"),
    ]

    operations = [
        migrations.CreateModel(
            name="OwnerSku",
            fields=[
                ("id", models.CharField(default=workbench.models.hex_uuid, editable=False, max_length=32,
                                         primary_key=True, serialize=False)),
                ("sku", models.CharField(max_length=120)),
                ("name", models.CharField(blank=True, default="", max_length=300)),
                ("series", models.CharField(blank=True, default="", max_length=200)),
                ("sub_category", models.CharField(blank=True, default="", max_length=200)),
                ("size", models.CharField(blank=True, default="", max_length=120)),
                ("material", models.CharField(blank=True, default="", max_length=300)),
                ("active", models.BooleanField(default=True)),
                ("source", models.CharField(default="manual", max_length=32)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                             related_name="owner_skus", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["sku", "id"]},
        ),
        migrations.AddConstraint(
            model_name="ownersku",
            constraint=models.UniqueConstraint(Lower("sku"), "owner", name="uniq_owner_sku_code"),
        ),
        migrations.CreateModel(
            name="OwnerSkuCostEntry",
            fields=[
                ("id", models.CharField(default=workbench.models.hex_uuid, editable=False, max_length=32,
                                         primary_key=True, serialize=False)),
                ("request_key", models.CharField(max_length=64)),
                ("payload_digest", models.CharField(max_length=64)),
                ("hs_code", models.CharField(blank=True, default="", max_length=40)),
                ("price", models.DecimalField(blank=True, decimal_places=6, max_digits=18, null=True)),
                ("price_currency", models.CharField(blank=True, default="", max_length=3)),
                ("cost_cny", models.DecimalField(blank=True, decimal_places=6, max_digits=18, null=True)),
                ("freight_cny", models.DecimalField(blank=True, decimal_places=6, max_digits=18, null=True)),
                ("units", models.DecimalField(blank=True, decimal_places=6, max_digits=18, null=True)),
                ("commission", models.DecimalField(blank=True, decimal_places=6, max_digits=18, null=True)),
                ("source", models.CharField(default="manual", max_length=32)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("sku", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,
                                           related_name="cost_entries", to="workbench.ownersku")),
            ],
            options={"ordering": ["-created_at", "-id"]},
        ),
        migrations.AddConstraint(
            model_name="ownerskucostentry",
            constraint=models.UniqueConstraint(fields=("sku", "request_key"), name="uniq_owner_sku_cost_request"),
        ),
        migrations.CreateModel(
            name="OwnerSkuImport",
            fields=[
                ("id", models.CharField(default=workbench.models.hex_uuid, editable=False, max_length=32,
                                         primary_key=True, serialize=False)),
                ("request_key", models.CharField(max_length=64)),
                ("payload_digest", models.CharField(max_length=64)),
                ("added", models.PositiveIntegerField(default=0)),
                ("updated", models.PositiveIntegerField(default=0)),
                ("skipped", models.PositiveIntegerField(default=0)),
                ("cost_entries", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                             related_name="owner_sku_imports", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-created_at", "-id"]},
        ),
        migrations.AddConstraint(
            model_name="ownerskuimport",
            constraint=models.UniqueConstraint(fields=("owner", "request_key"), name="uniq_owner_sku_import_request"),
        ),
        migrations.CreateModel(
            name="OwnerSkuMutation",
            fields=[
                ("id", models.CharField(default=workbench.models.hex_uuid, editable=False, max_length=32,
                                         primary_key=True, serialize=False)),
                ("request_key", models.CharField(max_length=64)),
                ("payload_digest", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                             related_name="owner_sku_mutations", to=settings.AUTH_USER_MODEL)),
                ("sku", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,
                                           related_name="mutations", to="workbench.ownersku")),
            ],
            options={"ordering": ["-created_at", "-id"]},
        ),
        migrations.AddConstraint(
            model_name="ownerskumutation",
            constraint=models.UniqueConstraint(fields=("owner", "request_key"), name="uniq_owner_sku_mutation_request"),
        ),
    ]
