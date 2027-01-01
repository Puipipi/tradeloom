"""Compare the review-only material trial and Excel request with independent quantities."""
from decimal import Decimal
from fractions import Fraction
from io import BytesIO

from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class RelayMaterialTrial(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = flow.TradeHandoffTests.verified_client(self)
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        flow.TradeHandoffTests.pricing_case(self)
        self.design = dict(name="花带", request="模拟", spec="卷带", width="25mm", color="蓝",
                           per_box=4, sample="样", fabric="仿麻")
        self.a = self.step("design", item="A", qty=7, length="１０ ＹＤＳ／卷", roll_size="9.144",
                           roll_unit="米", **self.design)

    def trial(self, action="bill_trial", **changes):
        args = dict(action=action, raw_extra="2.5", tubes=1, discs=2, per_bag=3, roll_labels=1,
                    box_labels=2, rolls="on", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        return self.client.post(self.step_url("material"), dict(args, **changes))

    def test_relay_multi_style_units_overage_and_carton_tails(self):
        self.step("design", item="B", qty=5, length="9.144 metres per roll", roll_unit="码",
                  roll_size=10, **self.design)
        self.step("material", item="A", material="P", category="包装材料", spare=10, spare_pricing="free",
                  vendor="模拟", name="管", purchase="P", tax="含税", arrival=flow.day(), sequence=1,
                  checks="对样", unit="个", usage=1, unit_price=2)
        version = self.order.revision
        trial = self.trial(style_codes=["A", "B", "A"]).context["bill"]
        totals = trial["totals"]
        # A yard is 36 inches at 25.4 mm per inch. Use fractions, independent of trade_units.
        net = 7 * 10 * 36 * Fraction(254, 10000) + 5 * Fraction(9144, 1000)
        self.assertEqual(Fraction(totals["net"]), net)
        self.assertEqual(Fraction(totals["gross"]), net * Fraction(41, 40))
        self.assertEqual([totals[k] for k in ("qty", "boxes", "bags", "tubes", "discs", "roll_labels", "box_labels")],
                         [12, 4, 6, 12, 24, 12, 8])
        self.assertEqual(len(trial["raw"]), 1)
        self.assertEqual(trial["raw"][0]["yards"], 123)
        book = load_workbook(BytesIO(self.trial("bill_book").content))
        self.assertEqual(Decimal(str(book["主料汇总"]["E2"].value)), Decimal("112.4712"))
        self.assertEqual(book["本单已登记备料"]["E2"].value, 7.7)
        self.assertEqual(sum(r[5] for r in book.active.values if r[3] == "纸管"), 12)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, version)

    def test_relay_distinct_confirmed_fabrics_are_not_one_component(self):
        self.step("design", item="B", qty=5, length="2 m/roll", **dict(self.design, fabric="丝绒"))
        trial = self.trial().context["bill"]
        self.assertEqual({r["code"]: r["gross"] for r in trial["raw"]},
                         {"A": Decimal("65.6082"), "B": Decimal("10.25")})
        book = load_workbook(BytesIO(self.trial("bill_book").content))
        self.assertEqual(book["主料汇总"]["D2"].value, "A")
        self.assertEqual(book["主料汇总"]["D3"].value, "B")

    def test_relay_legacy_inconsistent_or_partial_confirmation_stays_unpriced(self):
        # The newer alias parser recognizes raw text that older forms could store alongside a different length.
        for code, fields in (("B", dict(roll_size="10", roll_unit="米", length_metres="10")),
                             ("C", dict(roll_size="10", roll_unit="")),
                             ("D", dict(length="10m or 10yd")),
                             ("E", dict(length_metres="8"))):
            TradeStep.objects.create(order=self.order, actor=self.owner, kind="design",
                                     details=dict(self.a.details, item=code, **fields))
        page = self.trial()
        self.assertContains(page, "主料尚未算全")
        trial = page.context["bill"]
        self.assertEqual(trial["needs_length"], ["B", "C", "D", "E"])
        self.assertEqual(trial["totals"]["tubes"], 35)
        self.assertEqual(trial["raw"][0]["gross"], Decimal("65.6082"))
        book = load_workbook(BytesIO(self.trial("bill_book").content))
        self.assertEqual([r[5] for r in book.active.values if r[3] == "主料"][1:], ["待核对"] * 4)
