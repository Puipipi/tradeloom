"""A report paste must identify one worker or team before offering that row."""
from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_wages import wage_lines
from . import test_trade_handoff as workflow


def line(person):
    return f"今天，A款，卷带，{person}，３．１２５人时，合格20件，不良0件，投入20.375码，报废0.125码"


class ReportIdentityTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def prepare(self, *, mixed=False):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.plan, = workflow.TradeHandoffTests.prepare_reports(self, mixed=mixed)
        worker = get_user_model().objects.create_user(username="report-identity-r198")
        self.step("assign", member=worker.username, duty="report", method="分配")
        self.staff = EmailVerifiedClient()
        self.staff.force_login(worker)
        self.url = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"

    def preview(self, text, **options):
        return self.staff.post(self.url, dict(action="read_report", revision=self.order.revision,
                                              entry_text=text, **options))

    def test_unresolved_names_corrections_and_alternatives_stay_in_review(self):
        self.prepare()
        people = ["报工人待确认", "班组未分配", "报工人：小陈或小周", "报工人小陈改为小周", "更正为乙班",
                  "甲或乙班", "报工人小周？", "记录人：未知", "班组待定", "班组未定", "报工人：-",
                  "报工人：小林（待核实）", "报工人：小周→小林", "报工人：小周，改为小林",
                  "待定班", "报工人：小林（待定）", "班组：TBD", "记录人：unknown", "报工人：小周->小林"]
        pasted = "\n".join(map(line, people + ["甲班"]))
        rows = self.preview(pasted, entry_mode="lines").context["entry_rows"]
        self.assertEqual(len(rows), len(people) + 1)
        self.assertFalse(rows[-1]["notes"])
        self.assertEqual(rows[-1]["fields"]["operator"], "甲班")
        for row in rows[:-1]:
            with self.subTest(person=row["source"]):
                self.assertTrue(row["notes"])
                self.assertFalse(row["fields"]["operator"])
        selected = self.preview(pasted, entry_line="1:" + line(people[0]))
        self.assertFalse(any(selected.context["form"].initial.values()))
        single = self.preview(line("报工人小陈改为小周")).context["form"].initial
        self.assertFalse(any(single.get(k) for k in ("plan", "operator", "hours", "good", "used")))
        self.assertFalse(self.order.steps.filter(kind__in=("report", "work_rate", "payment")).exists())

    def test_choose_one_exact_line_then_explicitly_save_decimal_team_or_worker_entry(self):
        self.prepare()
        team, person = line("班组：A-02").replace("３．", "总人时：３．"), line("报工人：小林（夜班）")
        text = "\r\n".join([line("班组待定"), team, "", person])
        for n, source, name in [(4, person, "小林(夜班)"), (2, team, "A-02")]:
            before = self.order.steps.filter(kind="report").count()
            page = self.preview(text, entry_line=f"{n}:{source}")
            self.assertEqual(page.context.get("selected_entry"), n, page.context["entry_rows"])
            values = page.context["form"].initial
            self.assertEqual(values, dict(plan=str(self.plan.pk), day=workflow.day(), operator=name,
                                           hours="3.125", good="20", bad="0", used="20.375", waste="0.125"))
            self.assertEqual(self.order.steps.filter(kind="report").count(), before)
            data = dict(values, revision=self.order.revision)
            self.assertEqual(self.staff.post(self.url, data).status_code, 302)
            self.assertContains(self.staff.post(self.url, data), "本单已更新")
            self.order.refresh_from_db()
            reports = wage_lines(self.order)
            self.assertEqual(len(reports), before + 1)
            report = list(reports.values())[-1]
            self.assertFalse(report["versions"])
            saved = report["report"]
            self.assertNotIn("entry_text", saved)
            self.assertEqual([saved[k] for k in ("operator", "hours", "used", "waste")],
                             [name, "3.125", "20.375", "0.125"])
        self.assertFalse(self.order.steps.filter(kind__in=("work_rate", "payment")).exists())

    def test_mixed_units_repeated_amounts_and_invalid_decimals_are_not_selectable(self):
        self.prepare()
        text = line("甲班")
        variants = ["投入20.375米", "投入20,375码", "投入20.375码改为22码", "投入20.375码，投入22码",
                    "投入20.3750001码", "投入2 0.375码"]
        rows = [text.replace("投入20.375码", v) for v in variants]
        rows += [text.replace("20件", "20.5件"), line("班组：A-02")]  # A digit-comma-digit boundary stays ambiguous.
        pasted = "\n".join(rows)
        preview = self.preview(pasted, entry_mode="lines")
        self.assertTrue(all(row["notes"] for row in preview.context["entry_rows"]))
        self.assertFalse(any(self.preview(pasted, entry_line="1:" + rows[0]).context["form"].initial.values()))

    def test_multiple_material_units_require_manual_review_even_with_two_matching_text_units(self):
        self.prepare(mixed=True)
        text = line("甲班")
        page = self.preview(text, entry_line="1:" + text)
        self.assertContains(page, "单位与本款领料单位")
        self.assertFalse(any(page.context["form"].initial.values()))
        self.assertFalse(self.order.steps.filter(kind="report").exists())
