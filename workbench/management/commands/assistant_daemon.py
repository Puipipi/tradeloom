"""中心助手轮询守护进程：manage.py assistant_daemon [--once]。

由 scripts/start-workbench.ps1 -WithAssistant 拉起，与 runserver 分离；
循环体在 workbench.assistant.daemon，测试走 --once 或直接调纯函数。
"""

from django.core.management.base import BaseCommand

from workbench.assistant.daemon import AssistantDaemon


class Command(BaseCommand):
    help = "中心助手轮询守护进程：定时轮询邮箱/Cloudflare/站点地图连接并运行规则引擎。"

    def add_arguments(self, parser):
        parser.add_argument(
            "--once", action="store_true",
            help="执行单轮（心跳 + 到期轮询 + 规则引擎）后退出；测试与手动触发用",
        )

    def handle(self, *args, **options):
        daemon = AssistantDaemon(once=bool(options["once"]))
        mode = "单轮" if options["once"] else "常驻"
        self.stdout.write(f"assistant daemon started ({mode})")
        daemon.run_forever()
        self.stdout.write("assistant daemon stopped")
