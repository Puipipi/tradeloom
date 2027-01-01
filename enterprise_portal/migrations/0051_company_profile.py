from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal","0050_purchase_draft"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name="CompanyProfile", fields=[
            ("owner",models.OneToOneField(primary_key=True,serialize=False,
                on_delete=django.db.models.deletion.PROTECT,to=settings.AUTH_USER_MODEL)),
            ("revision",models.PositiveIntegerField(default=1)),
            ("updated",models.DateTimeField(auto_now=True)),
            ("name_cn",models.CharField(max_length=160)),
            ("address_cn",models.CharField(max_length=240, blank=True)),
            ("name_en",models.CharField(max_length=160, blank=True)),
            ("address_en",models.CharField(max_length=240, blank=True)),
            ("registration",models.CharField(max_length=64, blank=True)),
            ("representative",models.CharField(max_length=80, blank=True)),
            ("contact",models.CharField(max_length=80, blank=True)),
            ("reach",models.CharField(max_length=160, blank=True)),
            ("customs",models.CharField(max_length=64, blank=True)),
            ("trade_ref",models.CharField(max_length=90, blank=True)),
            ("codes",models.TextField(max_length=600, blank=True)),
            ("capacity",models.TextField(max_length=1000, blank=True)),
            ("client_refs",models.TextField(max_length=800, blank=True)),
            ("cny_tail",models.CharField(max_length=4, blank=True)),
            ("usd_tail",models.CharField(max_length=4, blank=True)),
        ]),
    ]
