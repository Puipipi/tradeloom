"""Receipt-scoped supplier claims using synthetic owner submissions."""
from decimal import Decimal

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_trade_handoff as workflow
from enterprise_portal.trade_logic import state


class ClaimIsolationTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.new_order("CLAIM-1")

    def new_order(self, number):
        self.order = TradeOrder.objects.create(owner=self.owner, number=number, customer="模拟",
                                               currency="CNY", due=workflow.day(10))
        self.step("design", item="A", name="丝带", request="模拟", spec="卷带", color="红", qty=100,
                  per_box=50, sample="样")
        for sequence, material in enumerate(("M", "N"), 1):
            self.step("material", item="A", material=material, category="标准件", spare=0,
                      vendor="模拟甲厂", name=material, purchase="P", tax="含税", arrival=workflow.day(-3),
                      sequence=sequence, checks="对样", unit="码", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")

    def receive(self, lot="A-1", material="M", failed=0):
        return self.step("stock", material=material, movement="到货验收", day=workflow.day(-1),
                         amount=50, bad=0, location="仓", note="模拟", lot=lot, lot_units=20,
                         draw_pct=10, drawn=2, failed=failed, allowed_bad=0, inspection_rule="对样")

    def claim(self, receipt, issue):
        return dict(action="claim", receipt=receipt.pk, issue=issue, contact="甲", remedy="索赔",
                    deadline=workflow.day(), status="待追偿", expected="123.45", repaid=0, offset=0)

    def invalid_field(self, fields, field):
        revision = self.order.revision
        response = self.client.post(self.step_url("stock"), {
            **fields, "csrfmiddlewaretoken": self.csrf, "revision": revision,
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(field, response.context["claim_form"].errors)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)

    def test_order_receipts_and_claim_versions_do_not_cross(self):
        first = self.receive()
        record = self.step("stock", **self.claim(first, "FIRST-ONLY"))
        first_url = self.step_url("stock") + f"&claim={first.pk}"
        peer, _ = self.verified_client(self.other_owner)
        self.assertNotIn(b"FIRST-ONLY", peer.get(first_url).content)
        self.new_order("CLAIM-2")
        second = self.receive()
        fields = self.claim(second, "SECOND-ONLY")
        self.invalid_field(dict(fields, receipt=first.pk), "receipt")
        self.step("stock", "请从原记录点更新", **dict(fields, prior=record.pk))
        self.step("stock", **fields)
        page = self.client.get(self.step_url("stock") + f"&claim={first.pk}")
        self.assertContains(page, "SECOND-ONLY")
        self.assertNotContains(page, "FIRST-ONLY")
        form = page.context["claim_form"]
        self.assertNotIn(str(first.pk), dict(form.fields["receipt"].choices))
        self.assertFalse(form["prior"].value())
        self.assertFalse(form["issue"].value())
        self.assertNotContains(self.client.get(first_url), "SECOND-ONLY")

    def test_lots_and_materials_are_distinct_in_editor_and_trace(self):
        first, second, third = self.receive(), self.receive("A-2"), self.receive("A-1", "N")
        entries = {}
        for i, receipt in enumerate((first, second, third), 1):
            entries[str(receipt.pk)] = self.step("stock", **self.claim(receipt, f"ISSUE-{i}"))
        self.step("stock", "请从原记录点更新",
                  **dict(self.claim(second, "MIXED"), prior=entries[str(first.pk)].pk))
        for ref, record in entries.items():
            editor = self.client.get(self.step_url("stock") + "&claim=" + ref).context["claim_form"]
            self.assertEqual(editor["issue"].value(), record.details["issue"])
            self.assertEqual(editor["prior"].value(), str(record.pk))
        self.step("pack", item="A", first=21, length=40, width=30, height=20, net=9, gross=10,
                  marks="模拟", confirmed_marks="on")
        trace = self.client.get(self.step_url("pack") + "&box=21").context["trace"]
        self.assertEqual({r["ref"]: r["claim"].pk for r in trace["incoming"]},
                         {ref: record.pk for ref, record in entries.items()})
        self.assertEqual(trace["links"], [])

    def test_ambiguous_claim_cannot_select_a_different_receipt_or_recovery(self):
        first, second = self.receive(), self.receive("A-2")
        url = self.step_url("stock")
        fields = dict(self.claim(first, "PARTIAL"), repaid="20.05", offset="3.40", payment_proof="P1",
                      revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        before = list(self.order.steps.values_list("pk", "details"))
        for suffix, changes in (
            ("", {"receipt": [first.pk, second.pk]}),
            ("", {"expected": ["23.45", "123.45"]}),
            ("", {"repaid": ["25.05", "20.05"]}),
            ("", {"offset": ["0", "3.40"]}),
            ("", {"prior": ["123", ""]}),
            ("", {"payment_proof": ["P2", "P1"]}),
            ("", {"status": ["已结案", "待追偿"]}),
            (f"&order={self.order.pk}", {}),
            ("&tab=stock", {}),
        ):
            response = self.client.post(url + suffix, fields | changes)
            self.assertEqual(response.status_code, 403, (suffix, changes))
            self.order.refresh_from_db()
            self.assertEqual(self.order.revision, fields["revision"])
            self.assertEqual(list(self.order.steps.values_list("pk", "details")), before)
        self.assertEqual(self.client.post(url, fields).status_code, 302)
        claim = self.order.steps.get(kind="claim").details
        self.assertEqual(claim["receipt"], str(first.pk))
        self.assertEqual(Decimal(claim["outstanding"]), 100)
        self.assertFalse(self.order.steps.filter(kind="payment").exists())

    def test_partial_cumulative_recovery_and_rejection_preserve_balances(self):
        receipt = self.receive()
        args = dict(self.claim(receipt, "PARTIAL"), repaid="20.05", offset="3.40", payment_proof="P1")
        for field in ("expected", "repaid", "offset"):
            self.invalid_field(dict(args, **{field: "-0.01"}), field)
            self.step("stock", "金额请填写到分", **dict(args, **{field: "0.001"}))
        initial = self.step("stock", **args)
        self.assertEqual(Decimal(initial.details["outstanding"]), 100)
        args.update(prior=initial.pk, repaid="21.05", offset="4.40", payment_proof="P2")
        self.step("stock", "超过本次要求", **dict(args, offset="102.41"))
        self.step("stock", "下调原金额", **dict(args, repaid="19"))
        update = self.step("stock", **args)
        self.assertEqual(Decimal(update.details["outstanding"]), 98)
        args.update(prior=update.pk, status="已结案", result_note="供应商拒绝赔付剩余款项")
        self.step("stock", "差额处理依据", **args)
        closed = self.step("stock", **dict(args, change_note="模拟差额处理凭据"))
        result = state(self.order)
        self.assertEqual(result["claims"][str(receipt.pk)].pk, closed.pk)
        self.assertEqual(len(result["groups"]["claim"]), 3)
        self.assertEqual(Decimal(closed.details["outstanding"]), 98)
        self.assertEqual((result["materials"]["M"].available, result["paid"], result["outflow"]), (50, 0, 0))
        self.assertNotContains(self.client.get(self.step_url("stock")), "待追偿已到期")

    def test_rejected_receipt_closes_without_an_invented_recovery(self):
        receipt = self.receive(failed=1)
        args = dict(self.claim(receipt, "REJECTED"), status="已结案", result_note="整批退回，拒赔",
                    change_note="模拟未追回依据")
        self.step("stock", "该批仍待复检", **args)
        self.step("stock", material="M", movement="整批退回", day=workflow.day(), amount=50, bad=0,
                  location="仓", note="模拟", lot="a-1")
        finished = self.step("stock", **args)
        self.assertEqual(Decimal(finished.details["outstanding"]), Decimal("123.45"))
        result = state(self.order)
        self.assertEqual((result["materials"]["M"].available, result["paid"], result["outflow"]), (0, 0, 0))
