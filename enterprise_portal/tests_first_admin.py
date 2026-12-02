import importlib.util
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.db import close_old_connections
from django.test import Client, TransactionTestCase, override_settings
from django.utils import timezone

from .first_admin import send_first_admin_code, verify_first_admin
from .models import EmailBindingChallenge, FirstAdminChallenge, WebsiteNotice


def admin_state():
    path = Path(__file__).resolve().parent.parent / "scripts/server-gui-admin.py"
    spec = importlib.util.spec_from_file_location("server_gui_admin", path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    return helper.administrator_state()


@override_settings(ENTERPRISE_LOGIN_MAIL_TEST_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class FirstAdminTests(TransactionTestCase):
    username = "setup-owner"
    email = "owner@example.invalid"
    password = "Synthetic-owner-91Z!"

    def setUp(self):
        super().setUp()
        WebsiteNotice.objects.get_or_create(pk=1)
        self.users = get_user_model().objects
        patcher = patch("enterprise_portal.login_mail.configured", return_value=True)
        self.configured = patcher.start()
        self.addCleanup(patcher.stop)

    def request_code(self, address=None):
        send_first_admin_code(self.username, address or self.email)
        return re.search(r"：([0-9]{8})", mail.outbox[-1].body).group(1)

    def verify(self, code, address=None, password=None):
        verify_first_admin(self.username, address or self.email, password or self.password, code)

    def test_missing_smtp_send_failure_wrong_code_and_expiry_never_create_account(self):
        self.configured.return_value = False
        with self.assertRaisesMessage(ValueError, "先配置 SMTP"):
            self.request_code()
        self.configured.return_value = True
        with patch("enterprise_portal.login_mail.send_binding_code", side_effect=OSError):
            with self.assertRaisesMessage(ValueError, "无法发送"):
                self.request_code()
        self.assertFalse(FirstAdminChallenge.objects.exists())
        code = self.request_code()
        self.assertFalse(self.users.exists())
        self.assertEqual(admin_state()["admin_email_state"], "missing")
        challenge = FirstAdminChallenge.objects.get()
        self.assertNotEqual(challenge.code_digest, code)
        wrong = "00000000" if code != "00000000" else "99999999"
        for _ in range(5):
            with self.assertRaisesMessage(ValueError, "不正确"):
                self.verify(wrong)
        with self.assertRaisesMessage(ValueError, "已失效"):
            self.verify(code)
        self.assertFalse(self.users.exists())
        FirstAdminChallenge.objects.update(last_sent_at=timezone.now() - timedelta(seconds=61))
        code = self.request_code()
        FirstAdminChallenge.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        with self.assertRaisesMessage(ValueError, "已失效"):
            self.verify(code)
        self.assertFalse(self.users.exists())

    def test_corrected_email_and_concurrent_confirmation_create_one_verified_account(self):
        wrong_address = "typo@example.invalid"
        old_code = self.request_code(wrong_address)
        self.assertEqual(mail.outbox[-1].to, [wrong_address])
        with self.assertRaisesMessage(ValueError, "邮箱已更改"):
            self.verify(old_code)
        with self.assertRaisesMessage(ValueError, "60 秒"):
            self.request_code()
        FirstAdminChallenge.objects.update(last_sent_at=timezone.now() - timedelta(seconds=61))
        code = self.request_code()
        self.assertEqual(mail.outbox[-1].to, [self.email])
        with self.assertRaisesMessage(ValueError, "密码未通过"):
            self.verify(code, password="password")
        self.assertFalse(self.users.exists())

        def verify_once(_):
            close_old_connections()
            try:
                self.verify(code)
                return True
            except ValueError:
                return False
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(sorted(workers.map(verify_once, range(2))), [False, True])
        user = self.users.get()
        self.assertEqual((user.username, user.email), (self.username, self.email))
        self.assertTrue(user.is_superuser and user.is_active and user.check_password(self.password))
        self.assertFalse(FirstAdminChallenge.objects.exists())
        self.assertEqual(EmailBindingChallenge.objects.get(user=user).verified_email, self.email)
        self.assertTrue(admin_state()["admin_email_verified"])
        self.assertEqual(admin_state()["admin_email_state"], "ready")
        with self.assertRaisesMessage(ValueError, "已创建"):
            self.request_code()

        client = Client()
        self.assertEqual(client.get("/enterprise/").status_code, 302)
        client.post("/accounts/login/", {"username": self.username, "password": self.password})
        login_code = re.search(r"：([0-9]{6})", mail.outbox[-1].body).group(1)
        self.assertEqual(client.post("/accounts/login/", {"action": "verify", "code": login_code}).status_code, 302)
        self.assertEqual(client.get("/enterprise/").status_code, 200)
        self.assertRedirects(client.post("/accounts/logout/"), "/accounts/login/")

    def test_legacy_assigned_and_pending_accounts_survive_without_verified_claim(self):
        user = self.users.create_superuser(self.username, self.email, self.password)
        self.assertEqual(admin_state()["admin_email_state"], "ready")
        self.assertFalse(admin_state()["admin_email_verified"])
        user.email = ""
        user.save(update_fields=["email"])
        self.assertEqual(admin_state()["admin_email_state"], "unbound")
        EmailBindingChallenge.objects.create(user=user, email=self.email)
        self.assertEqual(admin_state()["admin_email_state"], "pending")
        with self.assertRaisesMessage(ValueError, "已创建"):
            self.request_code()
        self.assertEqual(self.users.count(), 1)
