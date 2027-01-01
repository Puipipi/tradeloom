"""Owner-only quote list context across historical links, failed edits and sign-in changes."""
from datetime import timedelta
from html import unescape
import re
from uuid import uuid4

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import BusinessQuoteDraft, QuoteWorkingCopy
from enterprise_portal.owner_quotes import create_quote
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_owner_quotes as quotes


class QuotePageRecoveryTests(EmailVerifiedTestCase):
    verified_client = quotes.OwnerQuoteTests.verified_client
    payload = quotes.OwnerQuoteTests.payload
    post = staticmethod(quotes.OwnerQuoteTests.post)

    @classmethod
    def setUpTestData(cls):
        quotes.OwnerQuoteTests.setUpTestData.__func__(cls)
        cls.route = reverse("enterprise-owner-quote-drafts")
        cls.recall = reverse("enterprise-trade-operations") + "?report=recall"
        base = cls.payload(cls, customer_label="测试客户", item_label="检索丝带 38mm")
        day = (timezone.localdate() - timedelta(days=1)).isoformat()
        cls.old, _, _ = create_quote(cls.owner, dict(base, item_label="检索丝带 38mm 原版",
                                                      quote_date=day, basis_date=day), uuid4().hex)
        for _ in range(100):
            create_quote(cls.owner, base, uuid4().hex)
        # Tie the newer quotes so the boundary at 50 depends on the UUID tie-breaker.
        BusinessQuoteDraft.objects.filter(owner=cls.owner).exclude(pk=cls.old.pk).update(updated_at=timezone.now())
        # A newer foreign row must not push the owner's 50th draft onto page two.
        cls.other, _, _ = create_quote(cls.other_owner, dict(base, item_label="检索丝带 38mm 其他人私有"), uuid4().hex)

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client(self.owner)

    def fields(self, action="revise", **changes):
        return dict(self.payload(customer_label="测试客户", item_label="新款丝带 38mm"), action=action,
                    request_key=uuid4().hex, copy_version="0", expected_revision="1", draft_id=str(self.old.pk),
                    csrfmiddlewaretoken=self.csrf) | changes

    def check_list(self, response, draft, number, status=200):
        self.assertEqual(response.status_code, status)
        page = response.context["draft_page"]
        self.assertEqual(page.paginator.count, 101)
        self.assertEqual(page.number, number)
        self.assertIn(draft.pk, [q.pk for q in page])
        self.assertContains(response, f'?draft={draft.pk}&amp;quotes_page={number}', status_code=status)
        self.assertNotContains(response, "其他人私有", status_code=status)

    def edit_and_age(self):
        self.assertEqual(self.post(self.client, self.fields()).status_code, 302)
        self.old.refresh_from_db()
        self.assertEqual(self.old.latest_revision, 2)
        self.check_list(self.client.get(self.route, {"draft": self.old.pk}), self.old, 1)
        # Simulate later edits of 100 other drafts without changing their immutable prices.
        BusinessQuoteDraft.objects.filter(owner=self.owner).exclude(pk=self.old.pk).update(
            updated_at=self.old.updated_at + timedelta(seconds=1))

    def keep(self):
        fields = self.fields("keep_input", item_label="未完成的私有修改")
        self.assertEqual(self.post(self.client, fields).json(), {"version": 1})
        return QuoteWorkingCopy.objects.get(owner=self.owner)

    def test_failed_revision_on_third_page_keeps_input_and_the_selected_list_row(self):
        opened = self.client.get(self.route, {"draft": self.old.pk, "quotes_page": 3})
        self.check_list(opened, self.old, 3)
        fields = self.fields(request_key=opened.context["revision_request_key"], margin_1="101")
        failed = self.post(self.client, fields)
        self.assertContains(failed, 'value="新款丝带 38mm"', status_code=400)
        self.assertEqual(self.old.revisions.count(), 1)
        self.check_list(failed, self.old, 3, status=400)
        saved = self.post(self.client, dict(fields, request_key=failed.context["revision_request_key"], margin_1="23"))
        self.assertEqual(saved.status_code, 302)
        self.check_list(self.client.get(saved.url), self.old, 1)
        self.assertEqual(self.old.revisions.count(), 2)

    def test_resume_relocates_older_revision_after_sign_in_without_exposing_other_accounts(self):
        copy = self.keep()
        url = self.route + f"?resume={copy.pk}"
        self.client.logout()
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(url).status_code, 404)
        self.assertNotContains(peer.get(self.route), "未完成的私有修改")
        registrar, _ = self.verified_client(self.registrar)
        self.assertEqual(registrar.get(url).status_code, 403)
        self.client, self.csrf = self.verified_client(self.owner)
        self.assertEqual(self.client.get(url + "&quotes_page=3").status_code, 404)
        page = self.client.get(url)
        self.assertContains(page, 'value="未完成的私有修改"')
        self.assertEqual(page.context["revision_request_key"], copy.key)
        self.check_list(page, self.old, 3)
        saved = self.post(self.client, self.fields(request_key=copy.key, copy_version="1",
                                                  item_label=copy.fields["item_label"]))
        self.assertEqual(saved.status_code, 302)
        self.assertFalse(QuoteWorkingCopy.objects.filter(pk=copy.pk).exists())
        self.assertEqual(self.client.get(url).status_code, 404)
        self.check_list(self.client.get(saved.url), self.old, 1)

    def test_stale_working_revision_stays_read_only_and_points_to_live_page(self):
        copy = self.keep()
        self.edit_and_age()
        self.client.logout()
        self.client, self.csrf = self.verified_client(self.owner)
        page = self.client.get(self.route, {"resume": copy.pk})
        self.assertContains(page, "查看最新版本 2")
        self.assertContains(page, 'value="未完成的私有修改"')
        self.assertNotContains(page, 'name="action" value="revise"')
        self.check_list(page, self.old, 3)
        self.check_list(self.client.get(self.route, {"draft": self.old.pk}), self.old, 3)
        self.assertEqual(self.old.revisions.count(), 2)

    def test_another_edit_moves_unfinished_quote_from_fiftieth_to_fifty_first(self):
        edge = BusinessQuoteDraft.objects.filter(owner=self.owner).order_by("-updated_at", "id")[49]
        self.check_list(self.client.get(self.route, {"draft": edge.pk}), edge, 1)
        fields = self.fields("keep_input", draft_id=str(edge.pk), item_label="页边界待续稿")
        self.assertEqual(self.post(self.client, fields).json(), {"version": 1})
        copy = QuoteWorkingCopy.objects.get(owner=self.owner)
        self.client.logout()
        editor, csrf = self.verified_client(self.owner)
        self.assertEqual(self.post(editor, self.fields(csrfmiddlewaretoken=csrf)).status_code, 302)
        editor.logout()
        current, _ = self.verified_client(self.owner)
        page = current.get(self.route, {"resume": copy.pk})
        self.assertContains(page, 'value="页边界待续稿"')
        self.assertEqual(page.context["draft"].pk, edge.pk)
        self.check_list(page, edge, 2)

    def test_lookup_beyond_first_search_page_opens_exact_old_version_and_its_list_page(self):
        self.edit_and_age()
        lookup = dict(csrfmiddlewaretoken=self.csrf, words="测试客户 检索丝带 38mm")
        first = self.client.post(self.recall, lookup)
        self.assertEqual(first.context["quote_total"], 101)
        pages = first.context["recall_pages"].paginator.num_pages
        self.assertGreater(pages, 1)
        self.assertContains(first, 'name="page" value="2"')
        last = self.client.post(self.recall, dict(lookup, page=pages))
        self.assertEqual(last.context["recall_pages"].number, pages)
        self.assertContains(last, "原版")
        self.assertNotContains(last, "其他人私有")
        link = self.route + f"?draft={self.old.pk}&revision=1"
        self.assertIn(link, [unescape(href) for href in re.findall('href="([^"]+)"', last.content.decode())])
        page = self.client.get(link)
        self.assertEqual(page.context["selected_revision"].revision, 1)
        self.assertNotContains(page, 'name="action" value="revise"')
        self.check_list(page, self.old, 3)
        self.assertContains(page, f'?draft={self.old.pk}&amp;revision=2&amp;quotes_page=3')
        self.check_list(self.client.get(self.route, {"draft": self.old.pk, "revision": 2, "quotes_page": 3}),
                        self.old, 3)

    def test_equal_timestamps_use_owner_only_uuid_rank_and_preserve_list_pagination(self):
        ordered = BusinessQuoteDraft.objects.filter(owner=self.owner).order_by("-updated_at", "id")
        self.check_list(self.client.get(self.route, {"quotes_page": "bad"}), ordered[49], 1)
        for index, number in ((49, 1), (50, 2), (99, 2), (100, 3)):
            draft = ordered[index]
            self.check_list(self.client.get(self.route, {"draft": draft.pk}), draft, number)
        self.assertEqual(self.client.get(self.route, {"draft": self.other.pk}).status_code, 404)
