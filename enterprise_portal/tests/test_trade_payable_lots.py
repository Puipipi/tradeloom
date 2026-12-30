from datetime import date

from django.test import SimpleTestCase
from django.urls import reverse

from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from enterprise_portal.trade_payables import obligations
from . import test_trade_handoff as workflow


class PayableHistoryTests(SimpleTestCase):
    terms = dict(vendor="A", purchase="P", purchase_group="1", total_cny="200", advance="0",
                 credit_days="5", lines={"M": "100"})
    receipt = dict(movement="到货验收", material="M", day="2028-02-29", amount="100", bad="0")

    def test_payable_lots_ambiguous_legacy_or_partial_key_never_completes_two_purchases(self):
        second = dict(self.terms, vendor="B", purchase_group="2")
        rows = [self.receipt, dict(self.receipt, accepted_purchase="P"), dict(self.receipt, accepted_vendor="A")]
        bills = obligations([self.terms, second], rows, {})
        self.assertEqual([b["due"] for b in bills.values()], [None, None])
        explicit = dict(self.receipt, accepted_vendor="A", accepted_purchase="P")
        bills = obligations([self.terms, second], rows + [explicit], {})
        self.assertEqual(bills["A", "P"]["due"], date(2028, 3, 5))
        self.assertIsNone(bills["B", "P"]["due"])
        partials = [dict(self.receipt, amount=n) for n in ("40", "60")]
        self.assertEqual(obligations([self.terms], partials, {})["A", "P"]["full"], date(2028, 2, 29))

    def test_payable_lots_repeated_tagged_history_and_undated_hold(self):
        part = dict(self.receipt, lot="X", inspection="验收通过", amount="60",
                    accepted_vendor="A", accepted_purchase="P")
        held = dict(part, lot="Y", inspection="待复检", accepted_lines={"M": "110"})
        del held["day"]
        rows = [held, part, dict(part, lot="x"), dict(part, lot="Z", day="2028-02-30")]
        bill = obligations([self.terms], rows, {})["A", "P"]
        self.assertTrue(bill["changed"])
        self.assertIsNone(bill["due"])
        rows.append(dict(part, lot="Y", inspection="复检通过", amount="50", day="2028-03-02"))
        self.assertEqual(obligations([self.terms], rows, {})["A", "P"]["due"], date(2028, 3, 7))


class PayableLotFormTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step_url = workflow.TradeHandoffTests.step_url
    step = workflow.TradeHandoffTests.step
    pricing_case = workflow.TradeHandoffTests.pricing_case

    def test_payable_refuses_two_agreed_totals_for_one_purchase(self):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.pricing_case()
        line = self.step("material", item="A", material="M", category="标准件", spare=0, vendor="甲厂", name="M",
                         purchase="P", tax="含税", arrival=workflow.day(), sequence=1, checks="对样", unit="米",
                         unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        version = self.order.revision
        data = dict(purchase_group=line.pk, total_cny=["40", "400"], advance=0, credit_days=5, terms_proof="模拟")
        response = self.client.post(self.step_url("payable"), dict(data, csrfmiddlewaretoken=self.csrf, revision=version))
        self.order.refresh_from_db()
        self.assertEqual((response.status_code, self.order.revision, self.order.steps.filter(kind="payable").count()),
                         (403, version, 0))
        self.step("payable", **{**data, "total_cny": "400"})

    def test_payable_lots_free_spares_partial_acceptance_same_tag_reinspection_and_return(self):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.pricing_case()
        for i, code in enumerate(("M", "N"), 1):
            line = self.step("material", item="A", material=code, category="标准件", spare=3, spare_pricing="free",
                             vendor="甲厂", name=code, purchase="P", tax="含税", arrival=workflow.day(), sequence=i,
                             checks="对样", unit="米", unit_price=2, usage=1)
        self.step("review", decision="核对通过", sample="样", note="核对通过")
        self.step("payable", purchase_group=line.pk, total_cny=400, advance=0, credit_days=5, terms_proof="模拟")
        lot = dict(material="M", movement="到货验收", day=workflow.day(-4), amount=103, bad=0,
                   location="仓", note="模拟", lot="X", lot_units=20, draw_pct=10, drawn=2,
                   failed=1, allowed_bad=0, inspection_rule="模拟")
        self.step("stock", **lot)
        self.step("stock", **dict(lot, material="N", failed=0))
        self.step("stock", **dict(lot, lot="x", day=workflow.day(-3), failed=0, bad=3))
        self.step("stock", **dict(lot, lot="Y", amount=3, day=workflow.day(-2)))
        self.step("stock", movement="整批退回", material="M", lot="y", amount=3, bad=0, day=workflow.day(-1),
                  location="仓", note="模拟")
        before = state(self.order)
        self.assertEqual((before["materials"]["M"].received, before["materials"]["N"].received), (100, 103))
        self.assertEqual(before["materials"]["M"].billable, 100)
        self.assertEqual(before["materials"]["M"].required, 103)
        self.assertIsNone(before["obligations"]["甲厂", "P"]["full"])
        self.assertContains(self.client.get(self.step_url("payable")), "尾款未起算")
        self.step("stock", **dict(lot, lot="Z", failed=0, amount=3, day=workflow.day()))
        bill = state(self.order)["obligations"]["甲厂", "P"]
        self.assertEqual((bill["full"], bill["due"], bill["total"], bill["open"]),
                         (workflow.day(), workflow.day(5), 400, 400))
        self.assertFalse(self.order.steps.filter(kind__in=("payment", "settle")).exists())
