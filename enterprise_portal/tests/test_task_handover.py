"""Manager withdrawal must leave the worker's other order/report assignment usable."""
from datetime import date
from html.parser import HTMLParser
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit

from django.urls import reverse

from . import test_shift_sample_revision as shift
from . import test_trade_handoff as flow
from .test_report_retry_review import ReportEditor, ReportSetup


class Links(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.links = []
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs))


class TaskHandoverTests(ReportSetup):
    def setUp(self):
        self.today = self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 2, 28)))
        super().setUp()
        self.tasks = reverse("enterprise-trade-tasks")
        self.withdrawn, self.old_url = self.order, self.url
        self.old = self.entry(self.worker, self.old_url, 31)
        self.old["note"] = "OLD-DRAFT"
        # Reuse the revised sample, two stages and 100-piece instruction.
        shift.ShiftCardTests.prepare_reports(self)
        self.step("assign", member=self.member.username, duty="report", method="分配")
        self.active = self.order
        self.url = self.tasks + f"?order={self.active.pk}&tab=report"
        self.owner_url = self.step_url("report")
        self.open_active = self.worker.get(self.url)
        self.assertEqual(self.member_assignments(), {self.withdrawn.pk, self.active.pk})
        self.step("report", plan=self.front.pk, day=flow.day(), operator="甲班", hours=2, good=17,
                  bad=0, used=17, waste=0, note="PRIVATE-PRIOR")
        self.today.return_value = date(2028, 2, 29)
        self.start = self.active.revision
        self.order = self.withdrawn
        self.step("assign", member=self.member.username, duty="report", method="撤回")
        self.order = self.active
        self.assertEqual(self.member_assignments(), {self.active.pk})

    def member_assignments(self):
        return {o.pk for o in (self.active, self.withdrawn)
                if o.assignments.filter(member=self.member, duty="report").exists()}

    def submit(self, url, data):
        return self.worker.post(url, urlencode(data), content_type="application/x-www-form-urlencoded",
                                headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})

    def draft(self, page):
        values = ReportEditor(page).values
        return dict(self.fields, plan=self.front.pk, day=flow.day(), good=11, used=11, operator="乙班",
                    note="报工乙", revision=values["revision"], csrfmiddlewaretoken=values["csrfmiddlewaretoken"])

    def compare(self, page, added):
        self.active.refresh_from_db()
        self.assertEqual(self.active.revision, self.start + int(bool(added)))
        office = self.client.get(self.owner_url)
        self.assertContains(office, "PRIVATE-PRIOR")
        self.assertNotContains(page, "PRIVATE-")
        self.assertNotContains(page, "OLD-DRAFT")
        self.assertFalse(self.withdrawn.steps.filter(kind="report").exists())
        self.assertEqual([r.actor_id for r in page.context["history"]], [self.member.pk] if added else [])
        self.assertEqual(len(office.context["history"]), 2 if added else 1)
        for view in (page, office):
            self.assertEqual(view.context["order"].pk, self.active.pk)
            plans = view.context["plans"]
            first, second = plans[str(self.front.pk)], plans[str(self.back.pk)]
            self.assertEqual((first.done, first.left, first.done_today, first.next_count),
                             (17 + added, 83 - added, added, 83 - added))
            self.assertEqual((second.done, second.left, second.next_count), (0, 100, 17 + added))
            self.assertEqual(first.handoff_key, str(self.back.pk))
            self.assertContains(view, f"{17 + added} / {83 - added}")
            self.assertContains(view, "本版核对点：核对蓝色 38 毫米")
        reports = list(self.active.steps.filter(kind="report"))
        self.assertEqual([(r.actor_id, int(r.details["good"]), int(r.details["used"])) for r in reports],
                         [(self.owner.pk, 17, 17)] + ([(self.member.pk, 11, 11)] if added else []))
        self.assertTrue(all(str(r.details["plan"]) == str(self.front.pk) for r in reports))

    def review(self, response):
        self.assertContains(response, "本单已更新")
        editor = ReportEditor(response)
        self.assertEqual(editor.values["good"], "11")
        self.assertIn("required", editor.review)
        self.assertNotIn("checked", editor.review)
        self.assertNotIn("revision", editor.values)
        return editor

    def restart(self, response):
        self.assertContains(response, "放弃本次填写，重新查看本单任务")
        target = f"?order={self.active.pk}&tab=report"
        self.assertIn(target, [a["href"] for a in Links(response).links])
        clean = self.worker.get(urljoin(self.url, target))
        self.assertNotContains(clean, "确认这是新增报工")
        self.assertIn("revision", ReportEditor(clean).values)
        return clean

    def test_withdrawn_card_returns_to_only_survivor_and_saves_once(self):
        old_revision = self.withdrawn.revision
        for denial in (self.worker.get(self.old_url), self.submit(self.old_url, self.old)):
            self.assertContains(denial, "查看我的待办", status_code=404)
            self.assertIn("no-store", denial["Cache-Control"])
            self.assertNotContains(denial, "OLD-DRAFT", status_code=404)
            self.assertNotContains(denial, str(self.withdrawn.pk), status_code=404)
            self.assertNotContains(denial, "<form", status_code=404)
            self.assertEqual([a["href"] for a in Links(denial).links], [self.tasks])
        self.withdrawn.refresh_from_db()
        self.assertEqual(self.withdrawn.revision, old_revision)
        listing = self.worker.get(Links(denial).links[0]["href"])
        self.assertNotContains(listing, self.withdrawn.number)
        self.assertContains(listing, self.active.number)
        link, = [a["href"] for a in Links(listing).links if a.get("class") == "order"]
        self.assertEqual(link, f"?order={self.active.pk}")
        route = urljoin(self.tasks, link)
        current = self.worker.get(route)
        self.compare(current, 0)
        fresh = self.draft(current)
        wrong = self.submit(self.url, dict(fresh, plan=self.old["plan"]))
        self.assertEqual(wrong.status_code, 200)
        self.assertIn("plan", wrong.context["form"].errors)
        self.compare(self.worker.get(self.url), 0)
        receipt = self.submit(route, fresh)
        self.assertEqual(receipt.status_code, 302)
        query = parse_qs(urlsplit(receipt.url).query)
        self.assertEqual((query["order"], query["tab"]), ([str(self.active.pk)], ["report"]))
        retry = self.submit(route, fresh)
        unchecked = self.review(retry).values
        self.compare(retry, 11)
        self.review(self.submit(self.url, unchecked))
        returned = self.worker.get(receipt.url)
        self.assertContains(returned, "已保存 · 生产日报")
        self.assertNotContains(self.worker.get(receipt.url), "已保存 · 生产日报")
        self.compare(returned, 11)

    def test_stale_card_with_only_another_actors_report_has_no_history_target(self):
        response = self.submit(self.url, self.draft(self.open_active))
        self.review(response)
        self.compare(response, 0)
        self.assertNotContains(response, "<h2>已记录")
        self.assertNotContains(response, "请先核对下方「已记录」")
        self.assertContains(response, "本页没有可核对的日报，请先向负责人核实。")
        self.assertNotContains(response, 'href="#report-history"')
        self.compare(self.restart(response), 0)

    def test_duplicate_shows_personal_history_and_shared_progress(self):
        data = self.draft(self.worker.get(self.url))
        self.assertEqual(self.submit(self.url, data).status_code, 302)
        repeated = self.submit(self.url, data)
        self.review(repeated)
        self.compare(repeated, 11)
        self.assertContains(repeated, "工序进度包含本单所有人的报工。")
        self.assertContains(repeated, "「已记录」只列你登记的日报。")
        self.assertContains(repeated, 'href="#report-history"', count=1)
        self.assertContains(repeated, 'id="report-history"', count=1)
        self.compare(self.restart(repeated), 11)
        self.assertNotContains(self.client.get(self.owner_url), "只列你登记的日报")
