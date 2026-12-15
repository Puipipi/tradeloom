"""把人工跟进记录并入 CustomerAction。

原 CustomerFollowUp 与 CustomerAction 各自表达「跟进」的一半，互不联动；
合并后 origin 区分规则建议与人工记录，resolves 指向前者被后者关闭的那条建议。
存量跟进记录按 logged / completed 搬入，原表随后删除。
"""

import django.db.models.deletion
from django.db import migrations, models


def copy_follow_ups(apps, schema_editor):
    CustomerFollowUp = apps.get_model("workbench", "CustomerFollowUp")
    CustomerAction = apps.get_model("workbench", "CustomerAction")
    for row in CustomerFollowUp.objects.all().iterator():
        action = CustomerAction.objects.create(
            customer_id=row.customer_id,
            prediction=None,
            origin="logged",
            action_type="follow_up",
            suggestion=row.summary,
            happened_on=row.happened_on,
            channel=row.channel or "",
            due_on=row.next_follow_up_on,
            status="completed",
            note="",
            actor=row.actor or "local_workbench",
            decided_at=row.created_at,
        )
        CustomerAction.objects.filter(pk=action.pk).update(
            created_at=row.created_at,
            updated_at=row.created_at,
        )


def restore_follow_ups(apps, schema_editor):
    CustomerFollowUp = apps.get_model("workbench", "CustomerFollowUp")
    CustomerAction = apps.get_model("workbench", "CustomerAction")
    for row in CustomerAction.objects.filter(origin="logged").iterator():
        CustomerFollowUp.objects.create(
            customer_id=row.customer_id,
            happened_on=row.happened_on or row.created_at.date(),
            channel=row.channel or "other",
            summary=row.suggestion,
            next_follow_up_on=row.due_on,
            actor=row.actor,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("workbench", "0030_customer_follow_up"),
    ]

    operations = [
        migrations.AddField(
            model_name="customeraction",
            name="origin",
            field=models.CharField(
                choices=[("rule", "规则建议"), ("logged", "人工记录")],
                default="rule",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="customeraction",
            name="happened_on",
            field=models.DateField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="customeraction",
            name="channel",
            field=models.CharField(
                blank=True,
                choices=[
                    ("email", "邮件"),
                    ("phone", "电话"),
                    ("whatsapp", "WhatsApp"),
                    ("meeting", "会议 / 展会"),
                    ("other", "其他"),
                ],
                default="",
                max_length=16,
            ),
        ),
        migrations.AddField(
            model_name="customeraction",
            name="resolves",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="resolved_by",
                to="workbench.customeraction",
            ),
        ),
        migrations.AddField(
            model_name="customeraction",
            name="actor",
            field=models.CharField(default="local_workbench", max_length=32),
        ),
        migrations.AlterField(
            model_name="customeraction",
            name="prediction",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="actions",
                to="workbench.customerprediction",
            ),
        ),
        migrations.AlterField(
            model_name="customeraction",
            name="action_type",
            field=models.CharField(
                choices=[("follow_up", "Follow up")],
                default="follow_up",
                max_length=32,
            ),
        ),
        migrations.RemoveConstraint(
            model_name="customeraction",
            name="uniq_customer_action_prediction",
        ),
        migrations.AddConstraint(
            model_name="customeraction",
            constraint=models.UniqueConstraint(
                condition=models.Q(("prediction__isnull", False)),
                fields=("prediction", "action_type"),
                name="uniq_customer_action_prediction",
            ),
        ),
        migrations.RunPython(copy_follow_ups, restore_follow_ups),
        migrations.DeleteModel(
            name="CustomerFollowUp",
        ),
    ]
