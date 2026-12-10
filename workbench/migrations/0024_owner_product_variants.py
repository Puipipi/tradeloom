import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.db.models.functions import Lower

import workbench.models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("workbench", "0023_prospectsearch_site"),
    ]

    operations = [
        migrations.CreateModel(
            name="ProductVariant",
            fields=[
                ("id", models.CharField(default=workbench.models.hex_uuid, editable=False, max_length=32,
                                         primary_key=True, serialize=False)),
                ("variant_code", models.CharField(max_length=140)),
                ("name", models.CharField(max_length=200)),
                ("disabled", models.BooleanField(default=False)),
                ("source", models.CharField(default="manual", max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,
                                             related_name="product_variants", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["variant_code"]},
        ),
        migrations.CreateModel(
            name="VariantComponent",
            fields=[
                ("id", models.CharField(default=workbench.models.hex_uuid, editable=False, max_length=32,
                                         primary_key=True, serialize=False)),
                ("position", models.PositiveIntegerField()),
                ("item_ref", models.CharField(max_length=140)),
                ("quantity", models.CharField(max_length=40)),
                ("role", models.CharField(choices=[("main", "标配"), ("optional", "选配")], default="main", max_length=16)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("variant", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,
                                               related_name="components", to="workbench.productvariant")),
            ],
            options={"ordering": ["variant_id", "position", "id"]},
        ),
        migrations.AddConstraint(
            model_name="productvariant",
            constraint=models.UniqueConstraint(Lower("variant_code"), "owner", name="uniq_owner_product_variant_code"),
        ),
        migrations.AddConstraint(
            model_name="variantcomponent",
            constraint=models.UniqueConstraint(fields=("variant", "position"), name="uniq_variant_component_position"),
        ),
    ]
