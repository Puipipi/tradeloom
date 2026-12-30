"""No real key, provider, DNS, uploaded image or result-page requests."""
from io import BytesIO
import json
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from enterprise_portal import prospect_provider as provider
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import ProspectCompany, ProspectPage, ProspectSearch
from workbench.prospecting import pages, service


def reply(value):
    stream = BytesIO(json.dumps(value).encode())
    stream.status = 200
    return stream


class ProspectProviderTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("search-owner", email="owner@example.test")
        self.peer = User.objects.create_superuser("search-peer", email="peer@example.test")
        self.url = reverse("enterprise-prospect-discovery")
        self.client = self.login(self.owner)
        self.plan = {"batch-markets": ["DE"], "batch-mode": "retailer", "batch-products": ["缎带"],
                     "batch-photos": "https://img.example/red.png", "batch-approved": "on",
                     "batch-engines": ["Google", "Bing", "Qwant", "Ecosia"], "batch-crafts": ["print"]}
        self.key = self.enterContext(patch.object(provider, "_key", return_value="synthetic-key-only"))
        self.hosts = "img.example"
        self.enterContext(patch.object(provider, "_photo_hosts", side_effect=lambda: self.hosts))
        self.opener = self.enterContext(patch.object(provider.http, "build_opener")).return_value
        for obj, name in ((service, "start"), (service, "advance"), (pages, "fetch")):
            self.enterContext(patch.object(obj, name, side_effect=AssertionError("unexpected discovery")))

    def login(self, user):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(user)
        self.assertEqual(client.get(self.url).status_code, 200)
        return client

    def preview(self, **extra):
        return self.client.post(self.url, {**self.plan, **extra,
                                "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value})

    def execute(self, token, client=None, **extra):
        client = client or self.client
        return client.post(self.url, {"provider-token": token, "provider-decision": "run",
                           "provider-consent": "public_paid_once",
                           "csrfmiddlewaretoken": client.cookies["csrftoken"].value, **extra})

    def test_exact_three_requests_grouped_without_writes_or_key_display(self):
        page = self.preview()
        self.assertContains(page, "最多 3 次请求")
        self.assertContains(page, "可能按次计费")
        self.key.assert_not_called()
        self.opener.open.assert_not_called()
        token = page.context["provider_review"]["token"]
        self.opener.open.side_effect = [
            reply({"organic_results": [{"title": "Band", "link": "https://www.shop.example/de"},
                                        {"title": "Duplicate", "link": "https://www.shop.example/de"}]}),
            reply({"organic_results": [{"title": "Ribbon", "link": "https://shop.example/en"}]}),
            reply({"visual_matches": [{"title": "<script>Bad</script>", "link": "https://shop.example/bow"},
                                       {"title": "No", "link": "javascript:alert(1)"},
                                       {"title": "synthetic-key-only", "link": "https://shop.example/secret"},
                                       {"title": "Bad", "link": "https://shop.example/?tracking=a"},
                                       {"title": "No", "link": "https://127.0.0.1/a"}]})]
        page = self.execute(token)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "德国 · shop.example", count=1)
        self.assertContains(page, "&lt;script&gt;Bad&lt;/script&gt;")
        for text in ("javascript:", "synthetic-key-only", "tracking=a", 'href="https://shop.example',
                     'src="https://img.example', 'name="provider-token"'):
            self.assertNotContains(page, text)
        results = page.context["provider_run"]
        self.assertEqual([r["n"] for r in results["groups"][0]["sources"]], [1, 2, 3])
        self.assertEqual([r["omitted"] for r in results["log"]], [1, 0, 4])
        actual = []
        for args, kwargs in self.opener.open.call_args_list:
            target = args[0]
            self.assertIsNone(target.data)
            self.assertEqual(target.full_url.split("?")[0], "https://serpapi.com/search.json")
            self.assertEqual(kwargs["timeout"], 6)
            query = parse_qs(urlsplit(target.full_url).query)
            self.assertEqual(query.pop("api_key"), ["synthetic-key-only"])
            actual.append({k: v[0] for k, v in query.items()})
        self.assertEqual(actual, [
            dict(engine="google", gl="de", hl="de", q="Satinband Einzelhandel Deutschland bedruckt"),
            dict(engine="google", gl="de", hl="en", q="satin ribbon retail store Germany printed"),
            dict(engine="google_lens", country="de", hl="de", type="visual_matches", url=self.plan["batch-photos"])])
        self.assertEqual(self.execute(token).status_code, 409)
        self.assertEqual(self.opener.open.call_count, 3)
        for model in (ProspectCompany, ProspectSearch, ProspectPage):
            self.assertFalse(model.objects.exists())

    def test_consent_replay_identity_stale_and_cancellation(self):
        token = self.preview().context["provider_review"]["token"]
        self.assertEqual(self.execute(token, self.login(self.peer)).status_code, 409)
        self.assertEqual(self.execute(token, self.login(self.owner)).status_code, 409)
        self.assertEqual(self.execute(token + "x").status_code, 409)
        for changes, status in [
            ({"provider-consent": ""}, 403), ({"provider-token": [token, token]}, 400),
            ({"batch-mode": "intermediary"}, 400), ({"action": "retry"}, 400),
            ({"photo": SimpleUploadedFile("photo.jpg", b"bad")}, 400), ({"csrfmiddlewaretoken": ""}, 403)]:
            self.assertEqual(self.execute(token, **changes).status_code, status)
        updated = self.preview(**{"batch-mode": "intermediary"}).context["provider_review"]["token"]
        self.assertEqual(self.execute(token).status_code, 409)
        self.assertContains(self.execute(updated, **{"provider-decision": "cancel", "provider-consent": ""}), "已撤销")
        self.assertEqual(self.execute(updated).status_code, 409)
        token = self.preview().context["provider_review"]["token"]
        Session.objects.filter(session_key__startswith="plan-").update(expire_date=timezone.now())
        self.assertEqual(self.execute(token).status_code, 409)
        token = self.preview().context["provider_review"]["token"]
        self.owner.is_superuser = False
        self.owner.save()
        self.assertEqual(self.execute(token).status_code, 403)
        self.key.assert_not_called()
        self.opener.open.assert_not_called()

    def test_allowlist_cost_limit_and_no_configuration(self):
        token = self.preview().context["provider_review"]["token"]
        self.hosts = ""
        self.assertEqual(self.execute(token).status_code, 409)
        self.assertContains(self.preview(), "许可名单")
        self.hosts = "img.example"
        for forbidden in ("https://img.example.other.example/p.png", "https://sub.img.example/p.jpg"):
            self.assertNotContains(self.preview(**{"batch-photos": forbidden}), 'name="provider-token"')
        limit = self.preview(**{"batch-photos": "\n".join(f"https://img.example/{i}.png" for i in range(5))})
        self.assertContains(limit, "超过 6 次上限")
        self.assertNotContains(limit, 'name="provider-token"')
        manual = self.preview(**{"batch-photos": "", "batch-engines": ["Qwant", "Bing", "Ecosia"]})
        self.assertNotContains(manual, 'name="provider-token"')
        self.key.assert_not_called()
        self.key.return_value = ""
        token = self.preview().context["provider_review"]["token"]
        self.assertEqual(self.execute(token).status_code, 503)
        self.assertEqual(self.execute(token).status_code, 409)
        self.opener.open.assert_not_called()

    def test_partial_failures_and_deadline_are_not_qualified_leads(self):
        token = self.preview().context["provider_review"]["token"]
        self.opener.open.side_effect = [TimeoutError("synthetic-key-only"), reply({"error": "internal-private"}),
                                        reply({"visual_matches": [{"title": "image", "link": "https://shop.example/de"}]})]
        response = self.execute(token)
        self.assertContains(response, "未取得可核对的响应", count=2)
        self.assertContains(response, "https://shop.example/de")
        self.assertNotContains(response, "internal-private")
        self.assertNotContains(response, "synthetic-key-only")
        self.assertEqual(self.execute(token).status_code, 409)
        self.opener.open.side_effect = [reply({"organic_results": [], "extra": "x" * provider.MAX_BYTES})]
        token = self.preview().context["provider_review"]["token"]
        with patch.object(provider, "_clock", side_effect=[1, 2, 27, 28]):
            response = self.execute(token)
        self.assertContains(response, "未取得可核对的响应", count=1)
        self.assertContains(response, "未请求", count=2)
        self.assertEqual(self.opener.open.call_count, 4)

    def test_image_only_market_boundaries_and_dedup(self):
        token = self.preview(**{"batch-markets": ["DE", "FR"], "batch-products": [], "batch-engines": [],
                                "batch-mode": "intermediary", "batch-photos": "https://img.example/a.jpg\n" * 2}
                             ).context["provider_review"]["token"]
        self.opener.open.side_effect = [reply({"visual_matches": [
            {"title": "same", "link": "https://shop.example/same"}]}) for _ in range(2)]
        result = self.execute(token).context["provider_run"]
        self.assertEqual(result["mode"], "intermediary")
        self.assertEqual([group["market"] for group in result["groups"]], ["德国", "法国"])
        self.assertEqual(self.opener.open.call_count, 2)

    def test_single_use_is_reserved_before_first_provider_call(self):
        token = self.preview(**{"batch-markets": ["US"], "batch-photos": ""}).context["provider_review"]["token"]
        valid = {"provider-token": token, "provider-decision": "run", "provider-consent": "public_paid_once",
                 "csrfmiddlewaretoken": self.client.cookies["csrftoken"].value}
        self.assertEqual(self.client.post(self.url, valid, HTTP_SEC_FETCH_SITE="same-site").status_code, 403)
        self.assertEqual(self.client.post(self.url + "?history_page=1", valid).status_code, 400)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.key.assert_not_called()
        self.opener.open.assert_not_called()
        replays = []

        def during_request(*args, **kwargs):
            replays.append(self.execute(token).status_code)
            return reply({"organic_results": []})

        self.opener.open.side_effect = during_request
        response = self.execute(token)
        self.assertEqual(replays, [409])
        self.assertContains(response, "本批没有可展示的来源")
        self.opener.open.assert_called_once()
