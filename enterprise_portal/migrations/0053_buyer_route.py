from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal","0052_retail_observation"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name="BuyerRoute", fields=[
            ("id", models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
            ("purchaser", models.ForeignKey(on_delete=models.PROTECT,related_name="+",to="workbench.customer")),
            ("buyer", models.ForeignKey(on_delete=models.PROTECT,related_name="+",to="workbench.customer")),
            ("owner", models.ForeignKey(on_delete=models.PROTECT,to=settings.AUTH_USER_MODEL)),
            ("evidence", models.CharField(max_length=500)),
            ("mark", models.CharField(max_length=100, blank=True)),
            ("confirmed", models.BooleanField(default=False)),
            ("active", models.BooleanField(default=True)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
        ], options={"constraints":[
            models.UniqueConstraint(fields=("owner","purchaser","buyer"), condition=models.Q(active=True),
                                    name="tl_active_buyer_route"),
            models.CheckConstraint(condition=~models.Q(purchaser=models.F("buyer")), name="tl_route_distinct"),
        ]}),
    ]
