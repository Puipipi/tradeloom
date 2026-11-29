from uuid import UUID

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase

from .company_identity import can_rename_company, normalized_company_name
from .email_login import VERIFIED, fingerprint
from .models import CompanyIdentity


class CompanyIdentityTests(TestCase):
    def test_anonymous_connection_returns_only_durable_identity_and_disables_cache(self):
        url = "/api/connection-info/"
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(set(data), {"product", "protocol", "companyId", "companyName"})
        self.assertEqual(data["product"], "tradeloom-enterprise")
        self.assertEqual(data["protocol"], 1)
        self.assertEqual(UUID(data["companyId"]).version, 4)
        self.assertEqual(data["companyName"], "织贸企业工作台")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertFalse(response.cookies)
        CompanyIdentity.objects.filter(pk=1).update(company_name="合成测试公司")
        renamed = self.client.get(url).json()
        self.assertEqual(renamed["companyId"], data["companyId"])
        self.assertEqual(renamed["companyName"], "合成测试公司")
        self.assertEqual(self.client.post(url).status_code, 405)
        self.assertEqual(self.client.get(url, HTTP_HOST="outside.invalid").status_code, 400)
        CompanyIdentity.objects.filter(pk=1).delete()
        self.assertEqual(self.client.get(url).status_code, 503)
        self.assertFalse(CompanyIdentity.objects.exists())

    def test_rename_authority_rechecks_active_email_verified_local_database_admin(self):
        user = get_user_model().objects.create_superuser("fixture-admin", "fixture@example.invalid", "Synthetic-Test-Password")
        client = Client()
        client.force_login(user)
        session = client.session
        self.assertFalse(can_rename_company(session.session_key))
        session[VERIFIED] = fingerprint(user)
        session.save()
        self.assertTrue(can_rename_company(session.session_key))
        Group.objects.get_or_create(name="工厂登记员")[0].user_set.add(user)
        self.assertFalse(can_rename_company(session.session_key))
        self.assertFalse(can_rename_company("a" * 32))

    def test_display_names_reject_hidden_or_unbounded_text(self):
        self.assertEqual(normalized_company_name("  合成测试公司  "), "合成测试公司")
        for value in ["", "a" * 81, "A\nB", "A\u202eB", "A\u2028B", None]:
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalized_company_name(value)
