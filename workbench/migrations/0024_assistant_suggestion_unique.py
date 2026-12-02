# 中心助手建议：同一事件同一规则只允许一条建议（规则幂等）。

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('workbench', '0023_assistant'),
    ]

    operations = [
        migrations.AddConstraint(
            model_name='assistantsuggestion',
            constraint=models.UniqueConstraint(fields=('event', 'rule_id'), name='uniq_assistant_suggestion_event_rule'),
        ),
    ]
