import uuid
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("enterprise_portal","0049_staff_period")]
    operations = [
        migrations.CreateModel(name="PurchaseDraft", fields=[
            ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
            ("vendor",models.CharField(max_length=180)),
            ("purchase",models.CharField(max_length=180)),
            ("edition",models.CharField(max_length=48)),
            ("reason",models.CharField(max_length=240)),
            ("revision",models.PositiveIntegerField()),
            ("dated",models.DateField()),
            ("saved",models.DateTimeField(auto_now_add=True)),
            ("content",models.BinaryField()),
            ("order",models.ForeignKey(on_delete=django.db.models.deletion.PROTECT,to="enterprise_portal.tradeorder")),
        ], options={"constraints":[models.UniqueConstraint(
            fields=["order","vendor","purchase","edition"],name="tl_purchase_draft_version")]}),
        migrations.AddField(model_name="purchasereceipt",name="draft",field=models.ForeignKey(
            blank=True,null=True,on_delete=django.db.models.deletion.PROTECT,to="enterprise_portal.purchasedraft")),
    ]
