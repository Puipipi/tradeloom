"""A save indication belongs to one successful redirect in its originating session."""
from django.contrib.auth.models import User
from django.urls import reverse

from enterprise_portal.models import CurrencyWatch
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase


class WatchReceiptTests(EmailVerifiedTestCase):
    notice = "已保存本币种的提醒设置。"

    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("watch-a", email="watch-a@example.invalid")
        self.peer = User.objects.create_superuser("watch-b", email="watch-b@example.invalid")
        self.client.force_login(self.owner)
        self.tab = EmailVerifiedClient()
        self.tab.force_login(self.owner)
        self.other = EmailVerifiedClient()
        self.other.force_login(self.peer)
        self.path = reverse("enterprise-deadlines") + "?watch=1"
        self.fields = dict(market="JP", target="4.15", direction="above", revision="0")

    def save(self, client, **edits):
        result = client.post(self.path, self.fields | edits)
        self.assertEqual(result.status_code, 302)
        self.assertTrue(result.url.endswith("#watch-" + edits.get("market", "JP")))
        return result.url

    def test_save_redirect_only_confirms_once_and_only_in_issuing_session(self):
        url = self.save(self.client)
        self.assertNotContains(self.other.get(url), self.notice)
        self.assertNotContains(self.tab.get(url), self.notice)
        self.assertContains(self.client.get(url), self.notice, count=1)
        self.assertNotContains(self.client.get(url), self.notice)
        self.assertFalse(CurrencyWatch.objects.filter(owner=self.peer).exists())

    def test_superseded_save_does_not_confirm_a_newer_setting(self):
        old = self.save(self.client)
        latest = self.save(self.tab, revision=1, direction="off", target="")
        self.assertNotContains(self.client.get(old), self.notice)
        self.assertContains(self.tab.get(latest), self.notice, count=1)
        self.assertEqual(self.client.post(self.path, self.fields).status_code, 409)
        config = CurrencyWatch.objects.get(owner=self.owner, market="JP")
        self.assertEqual((config.direction, config.target, config.revision), ("off", None, 2))

    def test_stale_link_does_not_consume_a_newer_or_different_market_confirmation(self):
        old = self.save(self.client)
        other = self.save(self.client, market="US", target="6.95")
        latest = self.save(self.client, revision=1, direction="below")
        self.assertNotContains(self.client.get(old), self.notice)
        self.assertContains(self.client.get(other), self.notice, count=1)
        self.assertContains(self.client.get(latest), self.notice, count=1)
        self.assertNotContains(self.client.get(other), self.notice)
        self.assertEqual(CurrencyWatch.objects.count(), 2)

    def test_legacy_or_repeated_query_markers_never_claim_a_save(self):
        self.assertNotContains(self.client.get(self.path + "&saved=JP"), self.notice)
        self.assertNotContains(self.client.get(self.path + "&saved=US&saved=JP"), self.notice)
        self.assertFalse(CurrencyWatch.objects.exists())
        url = self.save(self.client)
        self.assertNotContains(self.client.get(url.split("#")[0] + "&saved=JP"), self.notice)
        self.assertContains(self.client.get(url), self.notice, count=1)
