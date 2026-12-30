"""Numbered corrections must hold the referenced shift before explicit prefill."""
from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.tests import test_trade_handoff as workflow


class NumberedCorrectionTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url
    first = "今天，Ａ款，卷带，甲班，２．５人时，合格40件，不良0件，投入40码，报废0码"
    second = first.replace("甲班", "乙班").replace("40", "10")

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        workflow.TradeHandoffTests.prepare_reports(self)
        member = get_user_model().objects.create_user(username="numbered-note")
        self.step("assign", member=member.username, duty="report", method="分配")
        self.worker = EmailVerifiedClient()
        self.worker.force_login(member)
        self.report = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"

    def preview(self, text, **choice):
        data = dict(action="read_report", entry_text=text, revision=self.order.revision)
        response = self.worker.post(self.report, {**data, **(choice or {"entry_mode": "lines"})})
        self.assertContains(response, "尚未保存")
        self.assertFalse(self.order.steps.filter(kind="report").exists())
        return response

    def test_numbered_cancellation_blocks_selection_even_after_editing_text(self):
        original = self.first + "\r\n" + self.second
        self.assertContains(self.preview(original), "预填第 1 行")
        for note in ("第一条作废", "第 １ 条合格改为38件", "第1条扣2件"):
            with self.subTest(note=note):
                text = original + "\r\n" + note
                page = self.preview(text)
                self.assertContains(page, self.first)
                self.assertNotContains(page, "预填第 1 行")
                stale = self.preview(text, entry_line="1:" + self.first)
                self.assertContains(stale, "该行尚不能带入")
                self.assertFalse(any(stale.context["form"].initial.values()))
                other = self.preview(text, entry_line="2:" + self.second)
                self.assertEqual(other.context["form"].initial["good"], "10")

    def test_blank_lines_keep_physical_numbers_and_hold_ambiguous_entries(self):
        text = "\r\n".join((self.first, "", self.second, self.first.replace("甲班", "丙班")))
        for note, available in (("第二条扣2件", [1, 4]), ("第三条作废", [1]), ("第三行作废", [1, 4]),
                                ("第一条和第三行作废", [4]), ("第0条和第99条作废", [1, 3, 4])):
            with self.subTest(note=note):
                rows = self.preview(text + "\r\n" + note).context["entry_rows"]
                self.assertEqual([row["number"] for row in rows if not row["notes"]], available)
