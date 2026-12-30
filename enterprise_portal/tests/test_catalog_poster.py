import json
from unittest.mock import patch
from urllib.parse import urlencode

from django.core.files.uploadedfile import SimpleUploadedFile
from enterprise_portal import catalog_promotion as provider
from django.contrib.auth.models import Group, User
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase


class CatalogPosterTests(EmailVerifiedTestCase):
    def test_only_in_verified_owner_editor_outside_upload(self):
        owner = User.objects.create_superuser("poster-owner", email="synthetic@example.invalid")
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(owner)
        url = reverse("enterprise-catalog-images")
        page = client.get(url)
        self.assertEqual(page.status_code, 200)
        before, upload = page.content.decode().split('<form method="post"')
        for item in ("catalog-poster.js", "poster-kind", "poster-check", "poster-consent", "poster-download",
                     "不上传图片", "不自动发送", "未接入推广模型"):
            self.assertIn(item, before)
            self.assertNotIn(item, upload)
        self.assertNotIn("<form", before)
        token = client.cookies["csrftoken"].value
        fake = client.post(url, dict(csrfmiddlewaretoken=token, action="poster", brief="PRIVATE-TEST"))
        self.assertNotContains(fake, "PRIVATE-TEST", status_code=400)
        owner.groups.add(Group.objects.get_or_create(name="工厂登记员")[0])
        self.assertNotContains(client.get(url), "poster-brief", status_code=403)

class PromotionRequestTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("poster-ai", email="synthetic@example.invalid")
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-catalog-images")
        page = self.client.get(self.url)
        self.assertContains(page, 'id="poster-once"')
        self.assertContains(page, 'id="poster-request"')
        self.token = self.client.cookies["csrftoken"].value
        self.key = self.enterContext(patch.object(provider, "_promotion_key", return_value="synthetic-only"))
        self.opener = self.enterContext(patch.object(provider.http, "build_opener"))
        self.open = self.opener.return_value.open
        self.response = self.open.return_value.__enter__.return_value
        self.response.status = 200
        self.selection = dict(layout="split",palette="clay",heading=1,invitation=2)
        self.fake(json.dumps(self.selection))

    def fake(self, content, reason="stop"):
        self.response.read.return_value = json.dumps(dict(choices=[dict(
            finish_reason=reason,message=dict(role="assistant",content=content))])).encode()

    def post(self, *, csrf=True, extra=None, **changes):
        args = dict(action="promotion_idea",consent="public_text_once",product="丝带",material="红色色丁")
        return self.client.post(self.url, urlencode(args | changes,doseq=True),
                                content_type="application/x-www-form-urlencoded",
                                HTTP_X_CSRFTOKEN=self.token if csrf else "", **(extra or {}))

    def test_authorized_public_text_only_and_finite_reply(self):
        response = self.post()
        self.assertEqual(response.json(),{"selection":self.selection})
        self.assertIn("no-store",response["Cache-Control"])
        self.open.assert_called_once()
        req, = self.open.call_args.args
        self.assertEqual((req.full_url, self.open.call_args.kwargs["timeout"]),(provider.ENDPOINT,8))
        payload=json.loads(req.data)
        self.assertEqual(payload["model"],provider.MODEL)
        self.assertFalse(payload["stream"])
        self.assertEqual(len(payload["messages"]),2)
        self.assertEqual(json.loads(payload["messages"][1]["content"]),dict(product="丝带",material="红色色丁"))
        self.assertEqual(payload["messages"][0]["content"],provider._SYSTEM)
        self.assertNotIn("synthetic-only",str(payload))
        self.assertNotIn(self.token,str(payload))
        self.response.read.assert_called_once_with(32769)
        self.assertIsInstance(self.opener.call_args.args[0],provider.NoRedirect)

    def test_deny_optout_extra_fields_or_duplicate_input_before_key_access(self):
        for data in (dict(consent=""),dict(consent="yes"),dict(consent=["public_text_once"]*2),
                     dict(product=["丝带","蝴蝶结"]),dict(action=["promotion_idea","export"]),
                     dict(sku="sku"),dict(endpoint="test"),dict(material="a@b"),dict(product="SKU123"),
                     dict(material="a"*51),dict(product=""),dict(material="a\nb")):
            with self.subTest(data=data):
                self.assertIn(self.post(**data).status_code,(400,403))
        self.assertEqual(self.post(csrf=False).status_code,403)
        self.assertEqual(self.post(extra=dict(HTTP_SEC_FETCH_SITE="cross-site")).status_code,403)
        self.assertEqual(self.client.post(self.url,dict(action="promotion_idea",images=SimpleUploadedFile(
            "synthetic.png",b"dummy")),HTTP_X_CSRFTOKEN=self.token).status_code,400)
        self.owner.groups.add(Group.objects.get_or_create(name="工厂登记员")[0])
        self.assertEqual(self.post().status_code,403)
        self.key.assert_not_called()
        self.open.assert_not_called()

    def test_unconfigured_or_failed_never_discloses_internal_details(self):
        self.key.return_value=""
        self.assertEqual(self.post().json(),{"error":"not_configured"})
        self.open.assert_not_called()
        self.key.return_value="synthetic-only"
        self.open.side_effect=TimeoutError("PRIVATE-ERROR")
        self.assertEqual(self.post().json(),{"error":"unavailable"})
        self.assertEqual(self.open.call_count,1)

    def test_no_free_text_duplicate_keys_incomplete_or_excess_response(self):
        for content in ('{}', '["a"]', '{"layout":"ink","layout":"split","palette":"clay","heading":1,"invitation":2}',
                        json.dumps(dict(self.selection, title="<b>test</b>")), json.dumps(dict(self.selection,heading=True)),
                        json.dumps(dict(self.selection,invitation=4)),json.dumps(dict(self.selection,palette="other"))):
            self.fake(content)
            self.assertEqual(self.post().json(),{"error":"unavailable"})
        self.fake(json.dumps(self.selection),reason="length")
        self.assertEqual(self.post().status_code,502)
        self.response.read.return_value=b" "*32769
        self.assertEqual(self.post().status_code,502)
