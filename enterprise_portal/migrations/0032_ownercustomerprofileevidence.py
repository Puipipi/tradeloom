import uuid

from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("enterprise_portal", "0031_ownermarkettrial_basis"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="OwnerCustomerProfileEvidence",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("source_sha256", models.CharField(max_length=64)),
                ("source_row_refs", models.JSONField()),
                ("selected_fields", models.JSONField(default=list)),
                ("occurred_on", models.DateField()),
                ("order_reference", models.CharField(blank=True, default="", max_length=160)),
                ("stance", models.CharField(choices=[("supports", "支持"), ("contradicts", "相反"), ("unclear", "不确定")], max_length=12)),
                ("dimension", models.CharField(choices=[("price", "价格与议价"), ("information", "资料与决策分工"), ("tradeoff", "条件与选择"), ("decision_evidence", "决策依据与归属"), ("experience", "订单体验")], max_length=32)),
                ("signal", models.CharField(max_length=48)),
                ("basis", models.CharField(choices=[("customer_stated", "客户明确表达"), ("observed_choice", "实际选择"), ("owner_confirmed", "负责人确认"), ("assistant_inferred", "助手推断")], max_length=24)),
                ("note", models.CharField(blank=True, default="", max_length=500)),
                ("status", models.CharField(choices=[("pending", "待复核"), ("confirmed", "已确认"), ("rejected", "已否决"), ("withdrawn", "已撤回")], max_length=16)),
                ("request_key", models.CharField(max_length=64)),
                ("payload_digest", models.CharField(max_length=64)),
                ("revision", models.PositiveIntegerField()),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("customer", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="owner_profile_evidence", to="workbench.customer")),
                ("event", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="owner_profile_evidence", to="workbench.customerevent")),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="customer_profile_evidence", to=settings.AUTH_USER_MODEL)),
                ("source_candidate", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="owner_profile_evidence", to="workbench.intakecandidate")),
                ("source_mapping", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="customer_profile_evidence", to="enterprise_portal.workbookfieldmapping")),
                ("source_snapshot", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="owner_profile_evidence", to="workbench.workbooksnapshot")),
                ("workbook", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="customer_profile_evidence", to="enterprise_portal.workbookimport")),
            ],
            options={"ordering": ["created_at", "id"]},
        ),
        migrations.AddConstraint(
            model_name="ownercustomerprofileevidence",
            constraint=models.UniqueConstraint(fields=("owner", "request_key"), name="owner_profile_reqkey_uniq"),
        ),
        migrations.AddConstraint(
            model_name="ownercustomerprofileevidence",
            constraint=models.UniqueConstraint(fields=("owner", "event", "dimension", "signal", "revision"), name="owner_profile_revision_uniq"),
        ),
        migrations.AddIndex(
            model_name="ownercustomerprofileevidence",
            index=models.Index(fields=["owner", "customer", "event", "dimension"], name="owner_profile_timeline_idx"),
        ),
    ]
