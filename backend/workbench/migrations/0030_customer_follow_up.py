import django.db.models.deletion
import workbench.models
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('workbench', '0029_customer_profile'),
    ]

    operations = [
        migrations.CreateModel(
            name='CustomerFollowUp',
            fields=[
                ('id', models.CharField(default=workbench.models.hex_uuid, editable=False, max_length=32, primary_key=True, serialize=False)),
                ('happened_on', models.DateField()),
                ('channel', models.CharField(choices=[('email', '邮件'), ('phone', '电话'), ('whatsapp', 'WhatsApp'), ('meeting', '会议 / 展会'), ('other', '其他')], default='other', max_length=16)),
                ('summary', models.TextField()),
                ('next_follow_up_on', models.DateField(blank=True, null=True)),
                ('actor', models.CharField(default='local_workbench', max_length=32)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('customer', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='follow_ups', to='workbench.customer')),
            ],
            options={
                'ordering': ['-happened_on', '-created_at', '-id'],
                'indexes': [models.Index(fields=['customer', '-happened_on'], name='customer_followup_idx')],
            },
        ),
    ]
