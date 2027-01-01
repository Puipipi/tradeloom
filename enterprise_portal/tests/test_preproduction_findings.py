"""Synthetic owner sample confirmations, archive readback and individual reinspection."""
from io import BytesIO

from django.core.files.uploadedfile import SimpleUploadedFile
from openpyxl import load_workbook
from PIL import Image, PngImagePlugin

from enterprise_portal.models import OrderAttachment, WorkshopSampleImage
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_samples import PROOF_FINDINGS
from . import test_trade_handoff as flow


def picture(color="red"):
    buf = BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_text("comment", "PRIVATE-META")
    Image.new("RGB", (120, 90), color).save(buf, "PNG", pnginfo=info)
    return SimpleUploadedFile("PRIVATE-name.png", buf.getvalue())


class FindingsTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = flow.TradeHandoffTests.verified_client(self)
        self.ops = flow.reverse("enterprise-trade-operations")
        self.shipping = flow.reverse("enterprise-trade-shipping")
        flow.TradeHandoffTests.pricing_case(self)
        self.seal = dict(action="proof", item="A", version="V1", decision="确认封样",
                         evidence="PRIVATE-EVIDENCE", checkpoint="核对颜色", location="PRIVATE-CABINET")
        self.pending = dict(self.seal, decision="待客户确认", location="", checkpoint="", proof_sent=flow.day(-2))

    def test_late_replies_cannot_reopen_style_or_current_design(self):
        self.step("sample", **self.seal)
        self.step("sample", **dict(self.seal, location="移动样柜"))
        self.step("sample", **dict(self.pending, version="V2"))
        for data in (self.pending, self.seal):
            self.step("sample", "旧版回复", **dict(data, version="v1", evidence="new"))
        self.assertEqual(state(self.order)["proof_pending"], ["A"])
        self.step("sample", **dict(self.seal, version="V2"))
        self.step("design", item="A", name="丝带", request="变更", spec="卷带", color="绿",
                  qty=100, per_box=50, sample="样")
        for data in (self.pending, self.seal):
            self.step("sample", "旧版回复", **dict(data, version="V2", evidence="修改"))
        self.assertEqual(state(self.order)["proof_pending"], ["A"])
        self.step("sample", **dict(self.seal, version="V3"))
        self.assertFalse(state(self.order)["proof_pending"])

    def test_sealed_photo_is_private_immutable_and_not_a_workshop_copy(self):
        self.step("sample", "确认留存", **self.seal, proof_photo=picture())
        self.step("sample", "确认留存", **self.pending, proof_photo=picture(), proof_keep="on")
        self.step("sample", "确认留存", **self.seal, proof_photo=[picture(), picture()], proof_keep="on")
        self.step("sample", "静态封样图", **self.seal, proof_keep="on",
                  proof_photo=SimpleUploadedFile("broken.png", b"invalid"))
        self.assertFalse(OrderAttachment.objects.exists())
        peer, _ = flow.TradeHandoffTests.verified_client(self, self.other_owner)
        urls = []
        for n, color in enumerate(("red", "blue"), 1):
            seal = self.step("sample", **dict(self.seal, version=f"V{n}"), proof_photo=picture(color), proof_keep="on")
            url = self.step_url("sample") + f"&seal_photo={seal.pk}"
            urls.append(url)
            self.assertContains(self.client.get(self.step_url("sample")), f"seal_photo={seal.pk}")
            self.assertEqual(peer.get(url).status_code, 404)
            self.assertEqual(self.client.get(url + "&seal_photo=1").status_code, 404)
            img = self.client.get(url)
            self.assertEqual(img["Content-Type"], "image/jpeg")
            self.assertIn("no-store", img["Cache-Control"])
            self.assertNotIn(b"PRIVATE", img.content)
            self.assertEqual(img.content, bytes(seal.original.content))
            self.assertGreater(Image.open(BytesIO(img.content)).getpixel((2, 2))[0 if n == 1 else 2], 240)
        self.assertNotEqual(self.client.get(urls[0]).content, self.client.get(urls[1]).content)
        self.assertEqual(OrderAttachment.objects.count(), 2)
        self.assertFalse(WorkshopSampleImage.objects.exists())
        self.assertFalse(self.order.steps.filter(kind="plan").exists())

    def test_manual_dates_and_deliberate_review(self):
        self.step("sample", "不能在未来", **dict(self.pending, proof_sent=flow.day(1)))
        self.step("sample", **self.pending)
        self.step("sample", "早于本款", **self.seal, proof_reply=flow.day(-3))
        self.step("sample", "先核对勾选", **self.seal, proof_findings=["edge"])
        self.step("sample", "信息重复", **self.seal, proof_findings=["edge", "edge"], proof_share="on")
        self.step("sample", "信息重复", **dict(self.seal, item=["B", "A"]))
        self.step("sample", "待确认时", **self.pending, proof_findings=["edge"], proof_share="on")
        self.step("sample", "先核对勾选", **self.seal, proof_findings=["edge"], proof_share="true")
        self.assertEqual(self.order.steps.filter(kind="proof").count(), 1)
        self.assertTrue(state(self.order)["proof_pending"])

    def test_reviewed_points_follow_style_into_workbook_and_individual_recheck(self):
        self.step("sample", **self.pending)
        rejected = self.step("sample", **dict(self.pending, decision="退回整改", defect="PRIVATE-DEFECT",
                             proof_reply=flow.day(-1), proof_feedback="PRIVATE-REPLY", proof_share="on",
                             proof_findings=list(PROOF_FINDINGS)))
        self.assertContains(self.client.get(self.step_url("sample")), "PRIVATE-REPLY")
        seal = self.step("sample", **dict(self.seal, version="V2", correction="PRIVATE-RESULT"))
        self.step("design", item="B", name="丝带", request="模拟", spec="卷带", color="蓝",
                  qty=100, per_box=50, sample="样")
        other = self.step("sample", **dict(self.seal, item="B", checkpoint="另一款专用"))
        for i, item in enumerate(("A", "B"), 1):
            material = self.step("material", item=item, material="M"+item, category="标准件", spare=0,
                                 vendor="工厂", name="M", purchase="P", tax="含税", arrival=flow.day(),
                                 sequence=i, checks="对样", unit="码", usage=1, unit_price=2)
        self.step("review", decision="核对通过", sample="样", note="核对")
        expected = [str(rejected.pk)] + [f"{rejected.pk}:{i}" for i in range(1, 5)] + [str(seal.pk)]
        self.assertEqual(state(self.order)["items"]["A"].proof_ids, expected)
        review = self.client.get(self.step_url("review"))
        self.assertEqual([row.pk for _, row in review.context["items"]["A"].review_points],
                         [rejected.pk]*5 + [seal.pk])
        args = dict(csrfmiddlewaretoken=self.csrf, revision=self.order.revision)
        owner = flow.reverse("enterprise-deadlines")
        draft = self.client.post(f"{owner}?order={self.order.pk}&line={material.pk}&draft=1",
                                 dict(args, buyer="买方", supplier="工厂", dated=flow.day(), edition="R",
                                      payment="核对", quality="对样", secret="保密", breach="核对", confirmed="on"))
        book = load_workbook(BytesIO(draft.content))
        text = "\n".join(row[0] for row in book.worksheets[1].values)
        a, b = text.split("第 2 行")
        self.assertNotIn("PRIVATE-", text)
        self.assertEqual(a.count("来源样版 V1（本款式历史样）"), 5)
        self.assertNotIn("另一款专用", a)
        self.assertIn("另一款专用", b)
        instructions = self.client.post(self.step_url("review"), dict(args, action="instruction_book"))
        printed = str([list(ws.values) for ws in load_workbook(BytesIO(instructions.content))])
        self.assertNotIn("PRIVATE-", printed)
        for point in PROOF_FINDINGS.values():
            self.assertIn(point, a)
            self.assertNotIn(point, b)
            self.assertIn(point, printed)
        for move in ("到货验收", "生产领料"):
            self.step("stock", material="MA", movement=move, day=flow.day(), amount=100, bad=0, location="仓", note="模拟")
        plan = self.step("plan", item="A", process="卷带", station="机", operator="班", start=flow.day(),
                         machines=1, workers=1, rate=100, sequence=1)
        report = self.client.get(self.step_url("report"))
        for point in PROOF_FINDINGS.values():
            self.assertContains(report, point)
        self.assertNotContains(report, "PRIVATE-")
        self.step("report", plan=plan.pk, used=100, good=100, day=flow.day(), operator="甲", hours=3, bad=0, waste=0)
        check = dict(item="A", day=flow.day(), checked=10, defects=0, decision="通过", note="模拟")
        self.step("quality", "本次抽检的款号", **check, checked_proof=[*expected, other.pk])
        self.step("quality", "尚未逐项通过", **check, checked_proof=expected[1:])
        failed = self.step("quality", **dict(check, decision="待返工", defects=1), checked_proof=expected[1:])
        self.assertEqual([x[1] for x in failed.details["proof_results"]], [False] + [True]*5)
        passed = self.step("quality", **dict(check, decision="复检通过"), checked_proof=expected)
        self.assertEqual(passed.details["proof_results"], [[x, True] for x in [*PROOF_FINDINGS.values(), "核对颜色"]])
