import re
from email.message import Message
from unittest.mock import MagicMock, patch

from django.contrib.auth.models import Group, Permission, User
from django.test import override_settings
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import ProspectPage, ProspectSearch
from workbench.prospecting import pages


@override_settings(ROOT_URLCONF="config.enterprise_urls")
class EnterpriseProspectingOwnerRouteTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        owner_group = Group.objects.create(name="企业老板")
        owner_group.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        self.owner = User.objects.create_user("prospecting-owner", password="test-password")
        self.other = User.objects.create_user("prospecting-other", password="test-password")
        self.owner.groups.add(owner_group)
        self.other.groups.add(owner_group)
        self.url = reverse("enterprise-prospect-discovery")

    def verified_client(self, user):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(user)
        page = client.get(self.url)
        self.assertEqual(page.status_code, 200)
        csrf = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content)
        self.assertIsNotNone(csrf)
        return client, csrf.group(1).decode("ascii")

    def post(self, client, csrf, path, fields):
        return client.post(path, dict(fields, csrfmiddlewaretoken=csrf))

    def test_owner_route_persists_challenge_rechecks_once_and_denies_foreign_actions(self):
        client, csrf = self.verified_client(self.owner)
        other_client, other_csrf = self.verified_client(self.other)
        website = "https://owner-route.example/"
        connection = MagicMock()
        transport_response = connection.getresponse.return_value.__enter__.return_value
        transport_response.status = 403
        transport_response.headers = Message()
        transport_response.headers["cf-mitigated"] = "challenge"
        transport_response.headers["Content-Type"] = "text/html"
        fields = {
            "mode": "retailer", "product": "velvet ribbon", "market": "UK",
            "usage": "direct", "url": website,
        }
        with (
            patch.object(pages.http.client, "HTTPSConnection", return_value=connection),
            patch.object(
                pages.socket, "getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]
            ),
        ):
            response = self.post(client, csrf, self.url, fields)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(connection.request.call_count, 1)
            search = ProspectSearch.objects.get(owner_key=str(self.owner.pk))
            self.assertEqual(search.site["status"], "Cloudflare 网站要求浏览器验证，自动读取已停止（HTTP 403）")
            self.assertEqual(search.passes.count(), 1)
            challenge_pass = search.passes.get()
            reopened, reopened_csrf = self.verified_client(self.owner)
            self.assertContains(reopened.get(self.url + "?search=" + search.criteria), "重新检查此网站一次")
            recheck_url = self.url + "?search=" + search.criteria
            transport_response.headers = Message()
            transport_response.headers["Content-Type"] = "text/html"
            transport_response.status = 200
            transport_response.read.return_value = (
                b"<title>Independent shop</title><p>Visit our shop for velvet ribbon in London.</p>"
            )
            response = self.post(reopened, reopened_csrf, recheck_url, {
                "action": "recheck_site", "pass_id": challenge_pass.pk,
            })
            self.assertEqual(response.status_code, 302)
            self.assertEqual(connection.request.call_count, 2)
            search.refresh_from_db()
            self.assertEqual(search.site["status"], "已读取")
            self.assertEqual(search.passes.count(), 2)
            self.assertTrue(ProspectPage.objects.filter(url=website, content__title="Independent shop").exists())
            self.assertContains(reopened.get(recheck_url), "已读取")

            # Replaying the old pass cannot fetch the now-cleared challenge again.
            replay = self.post(reopened, reopened_csrf, recheck_url, {
                "action": "recheck_site", "pass_id": challenge_pass.pk,
            })
            self.assertEqual(replay.status_code, 302)
            self.assertEqual(connection.request.call_count, 2)
            self.assertEqual(search.passes.count(), 2)

            foreign_url = self.url + "?search=" + search.criteria
            self.assertEqual(other_client.get(foreign_url).status_code, 404)
            for action in ("recheck_site", "retry"):
                denied = self.post(other_client, other_csrf, foreign_url, {
                    "action": action, "pass_id": challenge_pass.pk,
                })
                self.assertEqual(denied.status_code, 404)
                self.assertEqual(connection.request.call_count, 2)
                self.assertEqual(search.passes.count(), 2)
