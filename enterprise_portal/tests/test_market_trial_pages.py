"""Owner trial history is independent from the SKU selection in the products pane."""
from datetime import timedelta
from html import unescape
import re
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.market_trials import trial_rows
from enterprise_portal.models import OwnerMarketTrial, OwnerMarketTrialOutcome
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.tests import test_owner_market_trials as trials
from workbench.models import OwnerSku


class MarketTrialPageTests(EmailVerifiedTestCase):
    verified_client = trials.OwnerMarketTrialTests.verified_client
    post = trials.OwnerMarketTrialTests.post

    @classmethod
    def setUpTestData(cls):
        trials.OwnerMarketTrialTests.setUpTestData.__func__(cls)
        cls.url = reverse("enterprise-workbench-products")
        today = timezone.localdate()
        cls.dates = dict(window_start=today, window_end=today, country="US", payload_digest="b" * 64)
        with patch("django.utils.timezone.now", return_value=timezone.now() - timedelta(days=1)):
            cls.ids = [OwnerMarketTrial.objects.create(
                owner=cls.owner, sku=cls.sku, id=f"{i:032x}", request_key=uuid4().hex, **cls.dates,
            ).pk for i in range(1, 52)]
        cls.last = cls.ids[-1]
        cls.foreign = OwnerMarketTrial.objects.create(
            owner=cls.other, sku=cls.other_sku, request_key=uuid4().hex, **cls.dates)
        OwnerMarketTrial.objects.create(owner=cls.owner, sku=cls.other_sku, request_key=uuid4().hex, **cls.dates)
        for i in range(26):
            OwnerSku.objects.create(owner=cls.owner, sku=f"FILTER-{i:02}")
        cls.filters = dict(q="trial & 1", owner_sku_q="FILTER-", owner_sku_active="active",
                           owner_sku_page="2", period_market="JP", period_month="2026-03")

    def article_ids(self, response):
        self.assertEqual(response.status_code, 200)
        return re.findall(r'<article\b[^>]*\sid="market-trial-([0-9a-f]{32})"', response.content.decode())

    def outcome(self, **kwargs):
        return dict(owner_sku_action="market_trial_outcome", trial_id=self.last, stage="sampled",
                    source_note="synthetic 51", occurred_on=str(self.dates["window_start"]),
                    request_key=uuid4().hex, **kwargs)

    def test_navigation_reaches_row_51_and_preserves_sku_choices_and_links(self):
        client, csrf = self.verified_client(self.owner)
        first = client.get(self.url, self.filters)
        self.assertEqual(self.article_ids(first), self.ids[:50])
        link = re.search(r'href="([^"]*market_trial_page=2[^"]*)"', first.content.decode())
        self.assertIsNotNone(link)
        href = unescape(link.group(1))
        self.assertEqual(urlsplit(href).fragment, "owner-market-trials")
        query = parse_qs(urlsplit(href).query)
        for key, value in self.filters.items():
            self.assertEqual(query[key], [value])
        second = client.get(href)
        self.assertEqual(self.article_ids(second), [self.last])
        self.assertContains(second, "market_trial_page=1")
        self.assertContains(second, reverse("enterprise-owner-market-trial-events", args=[self.last]))
        self.assertContains(second, reverse("enterprise-owner-quote-market-start", args=[self.last]))
        self.assertEqual([r["sku"].sku for r in second.context["owner_sku_trial_choices"]], ["FILTER-25"])
        form = second.content.decode().split('data-testid="market-trial-outcome">')[1].split("</form>")[0]
        hidden = dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', form))
        self.assertEqual(hidden["trial_id"], self.last)
        payload = {**self.outcome(), **hidden}
        saved = self.post(client, csrf, payload)
        self.assertEqual(self.article_ids(saved), [self.last])
        self.assertEqual(saved.context["owner_sku_page"].number, 2)
        self.assertEqual(saved.context["owner_sku_period"]["market"], "JP")
        self.assertEqual(saved.context["filters"]["q"], self.filters["q"])
        self.assertContains(client.get(href), "synthetic 51")
        self.assertNotContains(client.get(self.url), "synthetic 51")
        self.assertEqual(self.post(client, csrf, payload).status_code, 200)
        self.assertEqual(OwnerMarketTrialOutcome.objects.get().trial_id, self.last)
        other, token = self.verified_client(self.other)
        self.assertEqual(self.post(other, token, {**payload, "trial_id": self.foreign.pk}).status_code, 400)
        self.assertFalse(self.foreign.outcomes.exists())

    def test_history_does_not_promote_superseded_trials_for_comparison(self):
        older = timezone.now() - timedelta(days=2)
        with patch("django.utils.timezone.now", return_value=older):
            peer = OwnerMarketTrial.objects.create(
                owner=self.owner, sku=OwnerSku.objects.get(owner=self.owner, sku="FILTER-25"),
                request_key=uuid4().hex, **self.dates)
        history = trial_rows(self.owner, page=2)
        self.assertEqual([trial.pk for trial in history], [self.last, peer.pk])
        self.assertFalse(any(trial.market_trial_comparison for trial in history))

    def test_stale_outcome_returns_to_actual_trial_and_retains_legacy_form(self):
        client, csrf = self.verified_client(self.owner)
        fields = self.outcome()
        fields["trial_id"] = self.ids[49]
        OwnerMarketTrial.objects.create(owner=self.owner, sku=self.sku, request_key=uuid4().hex, **self.dates)
        saved = self.post(client, csrf, fields)
        self.assertEqual(self.article_ids(saved), self.ids[49:])
        self.assertContains(saved, "synthetic 51")
        self.assertEqual(OwnerMarketTrialOutcome.objects.get().trial_id, self.ids[49])
        invalid = self.post(client, csrf, {**fields, "stage": "invalid"})
        self.assertContains(invalid, f'id="market-trial-{self.ids[49]}"', status_code=400)
        self.assertEqual(OwnerMarketTrialOutcome.objects.count(), 1)

    def test_direct_return_and_invalid_or_foreign_page_requests(self):
        client, csrf = self.verified_client(self.owner)
        self.assertEqual(self.article_ids(client.get(self.url, {"market_trial_id": self.last})), [self.last])
        self.assertEqual(self.article_ids(client.get(self.url, {"market_trial_page": "999"})), [self.last])
        for value in ("0", "-1", "bad", "9999999999", ["2", "1"]):
            self.assertEqual(client.get(self.url, {"market_trial_page": value}).status_code, 400)
        for query in ({"market_trial_id": "bad"}, {"market_trial_id": [self.last, self.last]},
                      {"market_trial_id": self.last, "market_trial_page": "1"}):
            self.assertEqual(client.get(self.url, query).status_code, 400)
        self.assertNotContains(client.get(self.url, {"market_trial_id": self.foreign.pk}), self.foreign.pk)
        other, token = self.verified_client(self.other)
        self.assertEqual(self.article_ids(other.get(self.url, {"market_trial_page": "2"})), [self.foreign.pk])
        self.assertEqual(self.post(other, token, self.outcome()).status_code, 400)
        registrar = EmailVerifiedClient()
        registrar.force_login(self.registrar)
        self.assertEqual(registrar.get(self.url, {"market_trial_page": "2"}).status_code, 403)
        self.assertEqual(self.post(client, csrf, self.outcome(market_trial_filters="tampered")).status_code, 400)
        self.assertFalse(OwnerMarketTrialOutcome.objects.exists())

    def test_bounded_queries_on_both_pages(self):
        for number, expected in ((1, self.ids[:50]), (2, [self.last])):
            with self.assertNumQueries(4):
                rows = trial_rows(self.owner, page=number)
                self.assertEqual([row.pk for row in rows], expected)
                self.assertTrue(all(not row.market_outcomes for row in rows))
