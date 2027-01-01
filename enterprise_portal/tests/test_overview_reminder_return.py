"""Return to the overview's due-only lists after an edit, including page shrinkage."""
import re
from datetime import timedelta
from html import unescape
from urllib.parse import urljoin

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.deadlines import today
from enterprise_portal.models import CompanyMilestone, PurchaseReturn, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase


class ReminderReturnTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_superuser("pending-return")
        cls.day = today()
        cls.url = reverse("enterprise-deadlines")
        cls.order = TradeOrder.objects.create(owner=cls.owner, number="ONE", customer="测试", due=cls.day, currency="USD")
        for n in range(21):
            CompanyMilestone.objects.create(owner=cls.owner, title=f"事项{n}", category="办证", contact="跟进",
                                            due=cls.day, remind_on=cls.day, lead_days=0)
            PurchaseReturn.objects.create(order=cls.order, vendor="测试", purchase=f"采购{n}",
                                          sent=cls.day - timedelta(days=2), confirmed=cls.day, due=cls.day)

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        self.page = self.client.get(self.url + "?pending=1&m=2&p=2")

    def target(self, page, pattern):
        match = re.search(pattern, page.content.decode())
        self.assertIsNotNone(match, pattern)
        return urljoin(self.url, unescape(match[1]))

    def pending(self, page, m, p):
        self.assertContains(page, "当前只显示工作总览已提醒的事项和待跟进采购")
        self.assertEqual((page.context["matters"].number, page.context["contracts"].number), (m, p))

    def back(self, page):
        return self.client.get(self.target(page, r'href="([^"]+)">返回列表</a>'))

    def test_finish_last_on_page_then_stale_completion(self):
        entry = self.page.context["matters"][0]
        action = self.target(self.page, r'action="(\?edit=[^"]+)"')
        body = dict(action="done", revision=entry.revision)
        saved = self.client.post(action, body, follow=True)
        self.pending(saved, 1, 2)
        self.assertEqual(saved.context["matters"].paginator.count, 20)
        self.assertContains(saved, "记录已更新。", count=1)
        self.assertNotContains(self.client.get(saved.redirect_chain[-1][0]), "记录已更新。")
        stale = self.client.post(action, body)
        self.assertEqual(stale.status_code, 409)
        self.pending(self.client.get(self.target(stale, r'href="([^"]+)">回到列表</a>')), 1, 2)
        entry.refresh_from_db()
        self.assertEqual((entry.revision, entry.done_on), (2, self.day))

    def test_edit_and_postpone_from_pending(self):
        edit = self.target(self.page, r'href="(\?edit=[^"]+)"')
        self.pending(self.back(self.client.get(edit)), 2, 2)
        entry = self.page.context["matters"][0]
        data = dict(action="save", title=entry.title, category=entry.category, contact=entry.contact,
                    due=self.day + timedelta(days=3), lead_days=0, revision=entry.revision)
        self.pending(self.client.post(edit, data, follow=True), 1, 2)
        entry.refresh_from_db()
        self.assertEqual(entry.due, data["due"])

    def test_purchase_save_keeps_pending_origin_on_detail(self):
        contract = self.target(self.page, r'href="(\?contract=[^"]+)"')
        self.pending(self.back(self.client.get(contract)), 2, 2)
        entry = self.page.context["contracts"][0]
        data = dict(action="save", revision=entry.revision, contact="跟进", sent=entry.sent, confirmed=self.day,
                    workdays=3, override=self.day + timedelta(days=3))
        saved = self.client.post(contract, data, follow=True)
        self.assertContains(saved, "记录已保存。", count=1)
        self.assertEqual(saved.context["entry"].pk, entry.pk)
        self.assertNotContains(self.client.get(saved.redirect_chain[-1][0]), "记录已保存。")
        self.pending(self.back(saved), 2, 1)
        entry.refresh_from_db()
        self.assertEqual(entry.due, data["override"])

    def test_other_origins_and_only_single_page_numbers(self):
        entry = self.page.context["matters"][0]
        edit = f"{self.url}?edit={entry.pk}"
        self.assertFalse(self.back(self.client.get(edit)).context["pending_only"])
        order = self.client.get(f"{self.url}?order={self.order.pk}&pending=1")
        detail = self.client.get(self.target(order, r'href="(\?contract=[^"]+)"'))
        self.assertEqual(self.back(detail).context["order"], self.order)
        unusual = self.client.get(edit + "&pending=1&m=2&m=1&p=bad&saved=1")
        self.assertEqual(self.target(unusual, r'href="([^"]+)">返回列表</a>'), self.url + "?pending=1")
        self.assertFalse(self.back(self.client.get(edit + "&pending=0&pending=1")).context["pending_only"])
