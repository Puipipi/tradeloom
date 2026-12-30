from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal","0051_company_profile"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name="RetailObservation", fields=[
            ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
            ("day",models.DateField()),
            ("market",models.CharField(max_length=60)),
            ("store",models.CharField(max_length=100)),
            ("item",models.CharField(max_length=120)),
            ("spec",models.CharField(max_length=160)),
            ("currency",models.CharField(max_length=3)),
            ("unit",models.CharField(max_length=16)),
            ("amount",models.DecimalField(max_digits=15,decimal_places=6)),
            ("price",models.DecimalField(max_digits=15,decimal_places=6)),
            ("source",models.CharField(max_length=500)),
            ("owner",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,to=settings.AUTH_USER_MODEL)),
        ], options={
            "constraints":[models.UniqueConstraint(fields=["owner","market","store","item","spec","currency","unit","day"],
                                                  name="tl_retail_daily_variant")],
            "indexes":[models.Index(fields=["owner","-day"],name="tl_retail_by_day")],
        }),
    ]
