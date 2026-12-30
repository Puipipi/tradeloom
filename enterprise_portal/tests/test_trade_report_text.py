"""Single-entry workshop previews, including an actual assigned worker POST."""
from datetime import date
from types import SimpleNamespace
from unittest import TestCase

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_report_text import preview_text
from . import test_trade_handoff as workflow


def row(**details):
    return SimpleNamespace(details=details)


class WorkshopTextTests(TestCase):
    def setUp(self):
        self.snapshot = {
            "plans": {"1": row(item="A", process="卷带", station="一机"),
                      "2": row(item="B", process="包装", station="二机")},
            "materials": {"M": row(item="A", unit="码"), "N": row(item="B", unit="米")},
        }

    def read(self, text):
        initial, warnings = preview_text(text, self.snapshot, date(2024, 3, 1))
        return initial, "\n".join(warnings)

    def test_phone_whitespace_colons_line_endings_and_leap_day(self):
        result, notes = self.read("昨天 Ａ款 卷带 甲班\t总人时： 3.5\r\n合格 80 件 坏了 2 个\u2028用了 85 码，损耗 1 码")
        self.assertEqual(result, dict(plan="1", day=date(2024, 2, 29), operator="甲班",
                                      hours="3.5", good="80", bad="2", used="85", waste="1"))
        self.assertFalse(notes)
        for stamp in ("昨日", "2024-02-29", "2024/2/29", "2024年2月29日"):
            with self.subTest(stamp=stamp):
                values, notes = self.read(stamp + " 款号：A 工序：卷带 工位：一机 报工人：小周 ３人时 合格80件不良0件 用料80码报废0码")
                self.assertEqual(values["day"], date(2024, 2, 29))
                self.assertEqual(values["operator"], "小周")
                self.assertEqual((values["good"], values["bad"], values["waste"]), ("80", "0", "0"))
                self.assertFalse(notes)

    def test_spoken_totals_are_not_accepted_output(self):
        result, notes = self.read("做了三百，坏了八个")
        self.assertEqual(result["good"], "")
        self.assertEqual(result["bad"], "8")
        self.assertIn("总数", notes)
        result, _ = self.read("合格九十八件，次品两个")
        self.assertEqual((result["good"], result["bad"]), ("98", "2"))
        for phrase, expected in [("合格，三百件", "300"), ("合格：\r\n一百零一件", "101"),
                                 ("合格两百一十件", "210"), ("合格， 100 件", "100")]:
            self.assertEqual(self.read(phrase)[0]["good"], expected)
        self.assertFalse(self.read("2人3小时")[0]["hours"])

    def test_conflicts_never_combine_operators_days_stations_plans_or_amounts(self):
        for text in (
            "今天，A款，卷带，甲班，合格80件\r\n昨天，乙班，不良4件，3人时，报废5码",
            "报工人小陈，合格42件；报工人小周，不良2件",
            "今天 A款 甲班 合格48件\nB款 包装 2人时 不良3件",
            "A款，卷带，合格25件，合格28件，不良1件，用料30码",
            "工序卷带，合格100件，不良1件，工序包装，2人时",
            "A款，工位一机，工位二机，合格2件",
            "A款，卷带，报工人小张和小李，合格10件",
            "A款，甲班，合格10件；工序卷带，不良2件",
            "今天，昨天，A款，卷带，合格2件",
            "今天，A款，包装，甲班，合格2件",
            "A款，卷带，甲班，3人时，3人时，合格2件",
            "A款，卷带，甲班，用料1，投入100码，报废1码",
            "A款，合格10件，做了100件，坏了2个",
            "A款，卷带，甲班，合格2件，报废1码，损耗2码",
            "A款，卷带，甲班，合格1件\n小周 不良2件",
            "A款，卷带，报工人小张合格100件，不良1件",
        ):
            with self.subTest(text=text):
                result, notes = self.read(text)
                self.assertIn("分开粘贴", notes)
                self.assertFalse(any(result.get(k) for k in ("plan", "operator", "hours", "good", "bad", "used", "waste")))

    def test_consumption_requires_explicit_unambiguous_units(self):
        result, notes = self.read("A款 卷带，投入100，损耗0")
        self.assertEqual(notes.count("缺少单位"), 2)
        self.assertNotIn("used", result)
        self.assertNotIn("waste", result)
        result, notes = self.read("工序卷带，投入100米，损耗1码")
        self.assertNotIn("used", result)
        self.assertEqual(result["waste"], "1")
        self.assertIn("单位与本款领料单位", notes)
        self.snapshot["materials"]["X"] = row(item="A", unit="卷")
        result, notes = self.read("A款，投入100码，损耗1码")
        self.assertNotIn("used", result)
        self.assertNotIn("waste", result)
        self.assertIn("单位与本款领料单位", notes)

    def test_no_numeric_prefixes_or_invalid_dates(self):
        for raw in ("合格１，０００件", "合格1,000件", "合格1 000件", "合格1.5件", "合格三百多件",
                    "合格-1件", "合格100~200件", "合格1件或2件", "合格两三件", "合格一百二件"):
            with self.subTest(raw=raw):
                result, notes = self.read(raw)
                self.assertFalse(result["good"])
                self.assertIn("核对原句", notes)
        for raw in ("2024-02-31", "2024年3月2日", "2024/2-29", "2023-02-29", "1999-12-31"):
            with self.subTest(raw=raw):
                result, notes = self.read(raw + "，甲班，合格20件")
                self.assertFalse(result["day"])
                self.assertFalse(result["good"])
                self.assertIn("核对原句", notes)


class WorkshopPasteEndpointTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def test_explicit_line_preview_is_scoped_and_only_prefills_one_rechecked_row(self):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        _, second = workflow.TradeHandoffTests.prepare_reports(self, two_stages=True)
        member = get_user_model().objects.create_user(username="preview-lines")
        staff = EmailVerifiedClient()
        staff.force_login(member)
        url = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"
        one = "今天，A款，卷带，甲班，3人时，合格60件，不良0件，投入60码，报废0码"
        two = "昨天，A款，贴标，乙班，2人时，合格30件，不良1件，投入31码，报废1码"
        text = "\r\n".join([one, "", two, one.replace("60码", "60米"), "甲班，合格42件", "<测试>"])

        def preview(**changes):
            fields = dict(action="read_report", revision=self.order.revision, entry_mode="lines", entry_text=text)
            if "entry_line" in changes:
                fields.pop("entry_mode")
            return staff.post(url, fields | changes)

        self.assertEqual(preview().status_code, 403)
        self.step("assign", member=member.username, duty="report", method="分配")
        response = preview()
        self.assertEqual(response.status_code, 200)
        self.assertTrue("按行预览" in response.content.decode())
        self.assertContains(response, f'value="3:{two}"')
        self.assertContains(response, "预填第 1 行")
        self.assertContains(response, "预填第 3 行")
        self.assertNotContains(response, "预填第 4 行")
        self.assertContains(response, "单位与本款领料单位")
        self.assertContains(response, "&lt;测试&gt;")
        self.assertFalse(any(response.context["form"].initial.values()))
        self.assertEqual(preview(entry_line="3:" + two).context["form"].initial, dict(
            plan=str(second.pk), day=workflow.day(-1), operator="乙班", hours="2",
            good="30", bad="1", used="31", waste="1"))
        for changes in (dict(entry_line="4:" + one.replace("60码", "60米")),
                        dict(entry_line="5:甲班，合格42件"), dict(entry_line="99:" + one),
                        dict(entry_line="1:" + one, entry_text=two),
                        dict(entry_line="1:" + one.replace("3人时", "0人时"), entry_text=one.replace("3人时", "0人时")),
                        dict(entry_line="1:" + one, revision=0), dict(entry_text="班组甲\n" * 21),
                        dict(entry_text="甲" * 1201)):
            with self.subTest(changes=changes):
                self.assertFalse(any(preview(**changes).context["form"].initial.values()))
        for changes in (dict(entry_text=[one, two]), dict(entry_line=["1", "3"]),
                        dict(entry_mode=["lines", "lines"]), dict(entry_mode="lines", entry_line="1:" + one)):
            self.assertEqual(preview(**changes).status_code, 400)
        self.assertFalse(self.order.steps.filter(kind__in=("report", "work_rate")).exists())

    def test_mobile_worker_read_preview_conflict_and_explicit_save(self):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        first, second = workflow.TradeHandoffTests.prepare_reports(self, two_stages=True)
        member = get_user_model().objects.create_user(username="single-report-mobile")
        staff = EmailVerifiedClient()
        staff.force_login(member)
        url = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"
        text = "今日 Ａ款 卷带 报工人：小周\r\n３人时 合格 100 件 坏了零个\n用了 100 码 损耗 0 码"

        def preview(raw):
            return staff.post(url, dict(action="read_report", revision=self.order.revision, entry_text=raw))

        self.assertEqual(preview(text).status_code, 403)
        self.step("assign", member=member.username, duty="report", method="分配")
        conflict = preview("今天，甲班，卷带，合格60件\n昨天，乙班，贴标，不良2件")
        self.assertContains(conflict, "分开粘贴")
        self.assertFalse(any(conflict.context["form"].initial.values()))
        self.assertContains(preview("A款 卷带 投入100 报废0"), "缺少单位")
        page = preview(text)
        self.assertContains(page, "尚未保存")
        values = page.context["form"].initial
        self.assertEqual(values, dict(plan=str(first.pk), day=workflow.day(), operator="小周",
                                      hours="3", good="100", bad="0", used="100", waste="0"))
        self.assertFalse(self.order.steps.filter(kind="report").exists())
        payload = dict(values, revision=self.order.revision)
        self.assertEqual(staff.post(url, payload).status_code, 302)
        self.assertContains(staff.post(url, payload), "本单已更新")
        stored = self.order.steps.get(kind="report")
        self.assertNotIn("entry_text", stored.details)
        self.assertEqual(stored.details["operator"], "小周")
