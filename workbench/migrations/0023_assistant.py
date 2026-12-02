# 中心助手 v1：外部连接、事件、建议与 daemon 心跳四张表。

import workbench.models
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('workbench', '0022_product_variant'),
    ]

    operations = [
        migrations.CreateModel(
            name='AssistantConnection',
            fields=[
                ('id', models.CharField(default=workbench.models.hex_uuid, editable=False, max_length=32, primary_key=True, serialize=False)),
                ('connector_type', models.CharField(choices=[('email', '邮箱'), ('cloudflare', 'Cloudflare'), ('sitemap', '站点地图')], max_length=16)),
                ('name', models.CharField(max_length=120)),
                ('config', models.JSONField(default=dict)),
                ('credentials_encrypted', models.JSONField(blank=True, null=True)),
                ('state', models.JSONField(default=dict)),
                ('poll_interval_seconds', models.PositiveIntegerField(default=300)),
                ('status', models.CharField(choices=[('active', '正常'), ('disabled', '停用'), ('error', '异常')], default='disabled', max_length=16)),
                ('last_checked_at', models.DateTimeField(blank=True, null=True)),
                ('last_error', models.JSONField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'ordering': ['created_at', 'id'],
            },
        ),
        migrations.CreateModel(
            name='AssistantEvent',
            fields=[
                ('id', models.CharField(default=workbench.models.hex_uuid, editable=False, max_length=32, primary_key=True, serialize=False)),
                ('event_type', models.CharField(choices=[('email.new_message', '新邮件'), ('email.sent', '邮件已发出'), ('dns.changed', 'DNS 变更'), ('sitemap.changed', '站点地图变更'), ('connection.error', '连接异常')], max_length=32)),
                ('payload', models.JSONField(default=dict)),
                ('idempotency_key', models.CharField(max_length=200, unique=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('connection', models.ForeignKey(on_delete=models.CASCADE, related_name='events', to='workbench.assistantconnection')),
            ],
            options={
                'ordering': ['-created_at', '-id'],
            },
        ),
        migrations.CreateModel(
            name='AssistantSuggestion',
            fields=[
                ('id', models.CharField(default=workbench.models.hex_uuid, editable=False, max_length=32, primary_key=True, serialize=False)),
                ('rule_id', models.CharField(max_length=80)),
                ('title', models.CharField(max_length=200)),
                ('summary', models.TextField(max_length=2000)),
                ('subtask_proposals', models.JSONField(default=list)),
                ('status', models.CharField(choices=[('pending', '待处理'), ('accepted', '已接受'), ('ignored', '已忽略')], default='pending', max_length=16)),
                ('accepted_at', models.DateTimeField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('event', models.ForeignKey(on_delete=models.PROTECT, related_name='suggestions', to='workbench.assistantevent')),
                ('dispatch', models.ForeignKey(blank=True, null=True, on_delete=models.SET_NULL, related_name='assistant_suggestions', to='workbench.businessdispatch')),
            ],
            options={
                'ordering': ['-created_at', '-id'],
            },
        ),
        migrations.CreateModel(
            name='AssistantDaemonState',
            fields=[
                ('id', models.PositiveSmallIntegerField(default=1, primary_key=True, serialize=False)),
                ('pid', models.IntegerField()),
                ('started_at', models.DateTimeField(auto_now_add=True)),
                ('last_heartbeat_at', models.DateTimeField()),
            ],
        ),
    ]
