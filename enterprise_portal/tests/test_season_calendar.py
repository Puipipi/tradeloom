from datetime import date, timedelta
from html.parser import HTMLParser
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from enterprise_portal.deadlines import summary
from enterprise_portal.models import CompanyMilestone
from enterprise_portal.testing import EmailVerifiedTestCase


class Inputs(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.fields = {}
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "input" and "name" in values:
            self.fields[values["name"]] = values.get("value", "")


class SeasonCalendarTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_superuser("season-owner", email="season@example.test")
        self.client.force_login(self.owner)
        self.home = reverse("enterprise-deadlines")
        self.url = self.home + "?seasons=1"
        self.plan = {
            "contact": "业务甲", "lead_days": 3, "evidence": "内部核对表",
            "season-TOTAL_FORMS": 6, "season-INITIAL_FORMS": 0,
            "season-0-name": "春季新款", "season-0-target": "2028-01-12",
            "season-0-prep": 10, "season-0-samples": 4, "season-0-production": 12,
            "season-0-shipping": 7, "action": "preview",
        }

    def reviewed(self, plan):
        response = self.client.post(self.url, plan)
        self.assertContains(response, "确认保存")
        fields = Inputs(response).fields
        self.assertTrue(fields["review"])
        fields["action"] = "save"
        return fields

    @patch("enterprise_portal.deadlines.today", return_value=date(2027, 12, 10))
    def test_cross_year_preview_and_save_actual_returned_form(self, _today):
        self.assertContains(self.client.get(self.home), "年度开发日历")
        page = self.client.get(self.url)
        self.assertContains(page, "目标到货日")
        self.assertNotContains(page, "确认保存")
        fields = Inputs(page).fields
        self.assertEqual(fields["season-0-target"], "")
        fields.update(self.plan)
        reviewed = self.reviewed(fields)
        self.assertFalse(CompanyMilestone.objects.exists())
        result = self.client.post(self.url, reviewed, follow=True)
        self.assertContains(result, "春季新款")
        self.assertContains(result, "内部核对表")
        self.assertContains(result, "已保存开发事项。", count=1)
        self.assertNotContains(self.client.get(result.redirect_chain[-1][0]), "已保存开发事项。")
        rows = CompanyMilestone.objects.filter(owner=self.owner).order_by("due")
        self.assertEqual([row.due.isoformat() for row in rows],
                         ["2027-12-10", "2027-12-20", "2027-12-24", "2028-01-05", "2028-01-12"])
        for row in rows:
            self.assertEqual(row.remind_on, row.due - timedelta(days=3))
            self.assertEqual(row.contact, "业务甲")
            self.assertEqual(row.category, "新品开发")
        self.assertEqual(summary(self.owner)["due"], 1)
        self.assertContains(self.client.post(self.url, reviewed), "已有记录")
        self.assertEqual(rows.count(), 5)
        edit = self.home + "?edit=" + str(rows[0].pk)
        self.assertContains(self.client.get(edit), "新品开发")
        self.assertEqual(self.client.post(edit, {"action": "done", "revision": 1}).status_code, 302)
        self.assertEqual(summary(self.owner)["due"], 0)

    def test_multiple_seasons_overlap_leap_and_zero(self):
        plan = self.plan | {
            "season-1-name": "展会系列", "season-1-target": "2028-01-13", "season-1-prep": 2,
            "season-1-samples": 5, "season-1-production": 12, "season-1-shipping": 7,
            "season-2-name": "初夏", "season-2-target": "2028-03-01", "season-2-prep": 0,
            "season-2-samples": 0, "season-2-production": 0, "season-2-shipping": 1,
        }
        page = self.client.post(self.url, plan)
        self.assertContains(page, "打样时段重叠")
        self.assertContains(page, "2028-02-29")
        self.assertFalse(CompanyMilestone.objects.exists())
        self.assertEqual(self.client.post(self.url, self.reviewed(plan)).status_code, 302)
        self.assertEqual(CompanyMilestone.objects.count(), 15)
        self.assertEqual(CompanyMilestone.objects.filter(due=date(2028, 2, 29)).count(), 4)

    def test_invalid_or_incomplete_lines_never_partially_save(self):
        invalid = [
            {"season-1-name": "未填完"}, {"season-0-target": "2027-02-29"},
            {"season-0-target": "0001-01-01"}, {"season-0-shipping": -1},
            {"season-0-samples": "1.5"}, {"season-0-prep": ""}, {"lead_days": 366},
            {"season-TOTAL_FORMS": 99}, {"contact": " "},
            {key.replace("season-0-", "season-1-"): value for key, value in self.plan.items() if key.startswith("season-0-")},
        ]
        for change in invalid:
            with self.subTest(change=change):
                self.assertNotContains(self.client.post(self.url, self.plan | change), "确认保存")
        self.assertFalse(CompanyMilestone.objects.exists())

    def test_review_is_required_and_bound_to_current_inputs_and_owner(self):
        saved = self.reviewed(self.plan)
        for change in [{"review": ""}, {"review": "invalid"}, {"season-0-shipping": "8"}, {"contact": "另一人"}]:
            self.assertContains(self.client.post(self.url, saved | change), "重新预览")
        self.assertFalse(CompanyMilestone.objects.exists())
        other = get_user_model().objects.create_superuser("season-other", email="other@example.test")
        self.client.force_login(other)
        self.assertContains(self.client.post(self.url, saved), "重新预览")
        self.assertFalse(CompanyMilestone.objects.exists())
        self.assertEqual(self.client.post(self.url, self.reviewed(self.plan)).status_code, 302)
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(self.url), "春季新款")
        self.assertEqual(self.client.post(self.url, saved).status_code, 302)
        self.assertEqual(CompanyMilestone.objects.count(), 10)

    def test_permissions_and_request_origin(self):
        saved = self.reviewed(self.plan)
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertEqual(unverified.post(self.url, saved).status_code, 403)
        self.assertEqual(self.client.post(self.url, saved, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        self.assertEqual(self.client.post(self.url, {"action": "done"}).status_code, 400)
        self.client.force_login(get_user_model().objects.create_user("ordinary", email="member@example.test"))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, saved).status_code, 403)
        self.assertFalse(CompanyMilestone.objects.exists())
