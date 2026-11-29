"""Interactive bootstrap for a dedicated enterprise installation."""
from getpass import getpass

from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from enterprise_portal import login_mail
from enterprise_portal.first_admin import send_first_admin_code, verify_first_admin


class Command(BaseCommand):
    help = "Configure SMTP as needed and verify the first administrator's mailbox before creating the account."

    def handle(self, *args, **options):
        from django.contrib.auth import get_user_model

        if get_user_model().objects.filter(is_superuser=True).exists():
            raise CommandError("首个管理员已创建，请使用已有账号。")
        status = login_mail.configuration_status()
        try:
            if not status["smtp_from_email"]:
                smtp = {
                    "host": input("SMTP 主机: ").strip(),
                    "port": int(input("SMTP 端口: ")),
                    "security": input("加密方式 (ssl/starttls): ").strip().lower(),
                    "username": input("SMTP 账号: ").strip(),
                    "password": getpass("SMTP 授权密码: "),
                    "from_email": input("发件邮箱: ").strip(),
                }
                login_mail.configure(smtp, replace=status["smtp_configured"])
                del smtp
                self.stdout.write("SMTP 已配置。")
            username = input("首位管理员账号: ").strip()
            email = input("管理员邮箱: ").strip()
            send_first_admin_code(username, email)
            self.stdout.write("已发送验证码。验证成功后才会创建管理员。")
            code = getpass("邮箱验证码: ").strip()
            password = getpass("管理员密码: ")
            if password != getpass("确认管理员密码: "):
                raise ValueError("两次密码不一致。")
            verify_first_admin(username, email, password, code)
        except (ValidationError, ValueError, EOFError):
            raise CommandError("设置未完成，请核对输入后重试。") from None
        self.stdout.write(self.style.SUCCESS("首位管理员已创建，邮箱已验证。"))
