"""A task card must identify older sample checkpoints without changing the inspection list."""
from datetime import date
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedClient
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow
from .test_report_retry_review import ReportEditor, ReportSetup


NOTICE = "款式已更新，请向负责人核对本版实样。"


class ShiftCardTests(ReportSetup):
    def setUp(self):
        self.today = self.enterContext(patch("django.utils.timezone.localdate", return_value=date(2028, 2, 28)))
        super().setUp()

    def prepare_reports(self):
        self.order = TradeOrder.objects.create(owner=self.owner, number="SHIFT-A", customer="PRIVATE-BUYER",
                                               currency="CNY", due=flow.day(10))
        old = dict(item="A", name="带", request="PRIVATE-BRIEF", spec="卷带", width="25 毫米", color="红",
                   qty=100, per_box=50, sample="PRIVATE-SAMPLE")
        self.first_design = self.step("design", **old)
        self.step("material", item="A", material="M", category="标准件", spare=0, vendor="PRIVATE-VENDOR",
                  name="带", purchase="P", tax="含税", arrival=flow.day(), sequence=1, checks="对样",
                  unit="码", unit_price=2, usage=1)
        proof = dict(action="proof", item="A", evidence="PRIVATE-EVIDENCE", decision="确认封样",
                     location="PRIVATE-CABINET", version="PRIVATE-V1", checkpoint="核对红色 25 毫米")
        self.old_sample = self.step("sample", **proof)
        self.step("sample", **dict(proof, version="PRIVATE-V1B", checkpoint="核对边距"))
        review = dict(decision="核对通过", sample="PRIVATE-INSTRUCTION", note="核对通过")
        self.step("review", **review)
        self.assertTrue(state(self.order)["approved"])
        self.new_design = self.step("design", **dict(old, width="38 毫米", color="蓝"))
        pending = state(self.order)
        self.assertFalse(pending["approved"])
        self.assertEqual(pending["proof_pending"], ["A"])
        self.step("review", "请先确认本版产前样", **review)
        self.repeated = self.step("sample", **dict(proof, version="PRIVATE-V2A", checkpoint="核对边距"))
        self.new_sample = self.step("sample", **dict(proof, version="PRIVATE-V2", checkpoint="核对蓝色 38 毫米"))
        self.assertFalse(state(self.order)["approved"])
        self.instruction = self.step("review", **review)
        for movement in ("到货验收", "生产领料"):
            self.step("stock", material="M", movement=movement, amount=100, bad=0, day=flow.day(),
                      location="仓", note="模拟")
        plan = dict(item="A", station="机台", operator="甲班", start=flow.day(), machines=1,
                    workers=1, rate=100, task_sample="车间样柜 2")
        self.front = self.step("plan", process="卷带", sequence=1, **plan)
        self.back = self.step("plan", process="贴标", sequence=2, **dict(plan, station="标台", operator="乙班"))
        self.step("design", "变更请另开修订单", **old)
        self.step("sample", "产前样已锁定", **proof)
        return (self.front,)

    def submit(self, staff, data):
        return staff.post(self.url, urlencode(data), content_type="application/x-www-form-urlencoded",
                          headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})

    def compare(self, staff, front, back):
        page = staff.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "PRIVATE-")
        self.assertNotContains(page, "本单工钱")
        office = self.client.get(self.owner_url)
        item = office.context["items"]["A"]
        self.assertEqual((item.pk, item.details["width"], item.details["color"]), (self.new_design.pk, "38 毫米", "蓝"))
        self.assertEqual(office.context["proofs"]["A"].pk, self.new_sample.pk)
        self.assertEqual(self.new_sample.details["design_id"], self.new_design.pk)
        self.assertEqual(office.context["groups"]["review"][-1].pk, self.instruction.pk)
        self.assertTrue(office.context["approved"])
        self.assertEqual(office.context["proof_pending"], [])
        for view in (page, office):
            self.assertEqual(view.context["order"].pk, self.order.pk)
            plans = view.context["plans"]
            first, last = plans[str(self.front.pk)], plans[str(self.back.pk)]
            self.assertEqual((first.done, first.left, last.done, last.left), (front, 100-front, back, 100-back))
            self.assertEqual((first.next_count, last.next_count), (100-front, front-back))
            self.assertEqual(first.handoff_key, str(self.back.pk))
            self.assertIsNone(last.handoff)
            self.assertContains(view, f'href="#operation-{self.back.pk}"')
            self.assertContains(view, "贴标 · 标台")
            self.assertContains(view, f"{front} / {100-front}")
            self.assertContains(view, f"{back} / {100-back}")
        return page, office

    def test_revised_card_separates_history_from_current_in_both_views(self):
        worker, office = self.compare(self.worker, 0, 0)
        self.assertEqual(office.context["items"]["A"].proof_ids,
                         [str(self.old_sample.pk), str(self.repeated.pk), str(self.new_sample.pk)])
        for page in (worker, office, self.client.get(self.step_url("plan"))):
            card = page.content.decode().split("今日车间任务</h2>", 1)[1].split("</section>", 1)[0]
            self.assertEqual(card.count("车间样柜 2"), 2)
            self.assertEqual(card.count("核对红色 25 毫米"), 2)
            self.assertEqual(card.count("核对蓝色 38 毫米"), 2)
            self.assertEqual(card.count("改款前核对点：核对红色 25 毫米"), 2, "old checkpoint shown without revision")
            self.assertEqual(card.count("本版核对点：核对蓝色 38 毫米"), 2)
            self.assertEqual(card.count("本版核对点：核对边距"), 2)
            self.assertEqual(card.count("改款前核对点：核对边距"), 0)
            self.assertEqual(card.count(NOTICE), 2)
        self.expect_reports()

    def test_shift_reopen_late_form_withdrawn_line_and_manual_correction(self):
        original = self.entry(self.worker, self.url)
        self.assertEqual(self.submit(self.worker, original).status_code, 302)
        self.expect_reports(17)
        self.compare(self.worker, 17, 0)
        replacement = get_user_model().objects.create_user("shift-next")
        staff = EmailVerifiedClient(enforce_csrf_checks=True)
        staff.force_login(replacement)
        self.step("assign", member=self.member.username, duty="report", method="撤回")
        self.step("assign", member=replacement.username, duty="report", method="分配")
        denied = self.submit(self.worker, original)
        self.assertContains(denied, "返回企业首页", status_code=403)
        self.assertNotContains(denied, "车间样柜 2", status_code=403)
        self.today.return_value = date(2028, 2, 29)
        self.assertContains(staff.get(reverse("enterprise-trade-tasks")), self.order.number)
        new_shift, _ = self.compare(staff, 17, 0)
        current = new_shift.context["plans"][str(self.front.pk)]
        self.assertEqual((current.done_today, current.target_today), (0, 83))
        # Retain an older response until after a different form succeeds.
        delayed = staff.get(self.url)
        previous = ReportEditor(new_shift).values
        late = dict(self.fields, operator="乙班", good=22, used=22, revision=previous["revision"],
                    csrfmiddlewaretoken=previous["csrfmiddlewaretoken"])
        first = "今天，A款，卷带，乙班，3人时，合格22件，不良0件，投入22码，报废0码"
        corrected = first.replace("22", "11")
        draft = dict(action="read_report", entry_text="\n".join((first, corrected, "撤回第1条")),
                     revision=late["revision"], csrfmiddlewaretoken=late["csrfmiddlewaretoken"])
        held = self.submit(staff, dict(draft, entry_line="1:" + first))
        self.assertContains(held, "该行尚不能带入")
        self.assertNotContains(held, "预填第 1 行")
        selected = self.submit(staff, dict(draft, entry_line="2:" + corrected))
        editor = ReportEditor(selected).values
        self.assertEqual(editor["good"], "11")
        self.assertEqual(self.order.steps.filter(kind="report").count(), 1)
        receipt = self.submit(staff, editor)
        self.assertEqual(receipt.status_code, 302)
        self.assertContains(staff.get(receipt.url), "已保存 · 生产日报")
        delayed_fields = ReportEditor(delayed).values
        self.assertEqual(delayed_fields["revision"], previous["revision"])
        self.assertEqual(delayed.context["plans"][str(self.front.pk)].left, 83)
        late.update(revision=delayed_fields["revision"], csrfmiddlewaretoken=delayed_fields["csrfmiddlewaretoken"])
        for old in (late, editor):
            stale = self.submit(staff, old)
            self.assertContains(stale, "本单已更新")
            self.assertIsNotNone(ReportEditor(stale).review)
        self.assertContains(self.submit(staff, draft), "本单有更新")
        reopened, _ = self.compare(staff, 28, 0)
        self.assertEqual(ReportEditor(reopened).values["good"], "")
        next_op = dict(self.entry(staff, self.url, 9), operator="乙班", plan=self.back.pk, used=0)
        self.assertEqual(self.submit(staff, next_op).status_code, 302)
        self.compare(staff, 28, 9)
        records = self.order.steps.filter(kind="report").order_by("pk")
        self.assertEqual([(r.actor_id, int(r.details["good"])) for r in records],
                         [(self.member.pk, 17), (replacement.pk, 11), (replacement.pk, 9)])


class OriginalDesignTests(ReportSetup):
    def test_first_design_has_no_revision_warning(self):
        for page in (self.worker.get(self.url), self.client.get(self.owner_url)):
            self.assertNotContains(page, NOTICE)
            self.assertNotContains(page, "改款前核对点")
            self.assertContains(page, "样品柜 2")
