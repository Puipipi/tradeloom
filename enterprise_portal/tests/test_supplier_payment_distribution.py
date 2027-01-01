"""One supplier disbursement, explicit allocations, one owner order."""
from decimal import Decimal
from urllib.parse import urlencode

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow


class SupplierPaymentDistributionTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def prepare(self, currency="CNY", *, other_pair=False):
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="SYN-PO", customer="模拟客户",
                                               currency=currency, due=flow.day(30))
        self.url = self.step_url("payable")
        self.step("design", item="A", name="模拟件", request="模拟", spec="12 mm", color="蓝",
                  qty=10, per_box=5, sample="样")
        self.a, self.b, self.other = ("甲厂", "PO-A"), ("甲厂", "PO-B"), ("乙厂", "PO-B")
        self.buying = [self.a, self.a, self.b, self.other]
        if other_pair:
            self.buying.append(("乙厂", "PO-C"))
        for i, (vendor, purchase) in enumerate(self.buying, 1):
            self.step("material", item="A", material=f"M{i}", category="标准件", spare=0, vendor=vendor,
                      name=f"材料{i}", purchase=purchase, tax="含税", arrival=flow.day(), sequence=i,
                      checks="对样", unit="米", unit_price="5", usage=1)
        self.step("review", decision="核对通过", sample="样", note="已核对")
        purchases = self.client.get(self.url).context["purchases"]
        for key, group in purchases.items():
            first = group["purchase"] == "PO-A"
            self.step("payable", purchase_group=key, total_cny="130.15" if first else "80.20",
                      advance="40.10" if first else "15.20", advance_due=flow.day(), credit_days=15,
                      terms_proof="模拟约定")
        bills = self.client.get(self.url).context["obligations"]
        self.assertCountEqual(bills, set(self.buying))
        self.keys = {key: "share_" + str(bill["id"]) for key, bill in bills.items()}
        if currency == "CNY":
            prior = self.expense("OLD", "10.07")
            self.step("payable", action="settle", transaction_ref=prior.pk,
                      target_bill=bills[self.a]["id"], basis="上笔定金")
        self.transfer = self.expense("BATCH", "125.10" if currency == "CNY" else "18.05")

    def expense(self, ref, amount):
        return self.step("payment", direction="实际支出", amount=amount, day=flow.day(), ref=ref, note="模拟凭证")

    def split(self, a="115.06", b="10.04", other="", **changes):
        data = dict(action="settle", target_bill="split", transaction_ref=self.transfer.pk, amount_cny="",
                    basis="模拟对账和折算凭证", revision=self.order.revision, csrfmiddlewaretoken=self.csrf)
        data.update({self.keys[self.a]: a, self.keys[self.b]: b})
        if other:
            data[self.keys[self.other]] = other
        return data | changes

    def post(self, data):
        result = self.client.post(self.url, urlencode(data, doseq=True), content_type="application/x-www-form-urlencoded")
        self.order.refresh_from_db()
        return result

    def reject(self, data):
        before = self.order.revision, list(self.order.steps.values_list("pk", "details"))
        response = self.post(data)
        self.assertIn(response.status_code, (200, 400, 403))
        self.assertEqual((self.order.revision, list(self.order.steps.values_list("pk", "details"))), before)

    def balances(self, a, b, *, foreign=False):
        page = self.client.get(self.url)
        self.assertEqual(page.context["outflow"], Decimal("18.05" if foreign else "135.17"))
        self.assertEqual(self.order.steps.filter(kind="payment").count(), 1 if foreign else 2)
        for key, expected in ((self.a, a), (self.b, b), (self.other, "0 80.20 15.20 65.00")):
            bill = page.context["obligations"][key]
            self.assertEqual([bill[k] for k in ("paid", "open", "advance_open", "balance_open")],
                             list(map(Decimal, expected.split())), key)

    def test_open_purchase_selectors_use_the_actual_bill_ids(self):
        self.prepare()
        page = self.client.get(self.url)
        self.assertContains(page, 'value="split"')
        for bill in (self.a, self.b):
            self.assertContains(page, f'name="{self.keys[bill]}"', count=1)
        self.assertNotContains(page, f'name="{self.keys[self.other]}"')

    def test_different_suppliers_not_combined_even_when_each_has_two_open_purchases(self):
        self.prepare(other_pair=True)
        page = self.client.get(self.url)
        for key in self.keys.values():
            self.assertContains(page, f'name="{key}"', count=1)
        self.reject(self.split("115.06", "", "10.04"))

    def test_prior_installment_duplicate_whole_undo_and_rematch(self):
        self.prepare()
        self.balances("10.07 120.08 30.03 90.05", "0 80.20 15.20 65.00")
        first = self.split()
        self.assertEqual(self.post(first).status_code, 302)
        self.balances("125.13 5.02 0 5.02", "10.04 70.16 5.16 65.00")
        self.reject(first)  # Stale replay.
        self.reject(self.split())  # Same transfer with a fresh revision.
        undo = self.split("", "", target_bill="undo", basis="撤回本笔全部关联")
        self.assertEqual(self.post(undo).status_code, 302)
        self.balances("10.07 120.08 30.03 90.05", "0 80.20 15.20 65.00")
        self.reject(dict(undo, revision=self.order.revision))
        self.assertEqual(self.post(self.split("50.03", "75.07")).status_code, 302)
        self.balances("60.10 70.05 0 70.05", "75.07 5.13 0 5.13")

    def test_legacy_numeric_cny_payment_matches_exact_split_and_undo(self):
        self.prepare()
        self.transfer = self.order.steps.create(
            actor=self.owner, kind="payment", details=dict(self.transfer.details, ref="OLD-SPLIT", amount=125.1))
        before = list(self.order.steps.filter(kind="payment").values_list("pk", "details"))
        self.reject(self.split("115.059999"))
        self.assertEqual(self.post(self.split()).status_code, 302)
        page = self.client.get(self.url)
        self.assertEqual(page.context["obligations"][self.b]["open"], Decimal("70.16"))
        self.assertEqual(page.context["outflow"], Decimal("260.27"))
        self.reject(self.split())
        self.assertEqual(self.post(self.split("", "", target_bill="undo")).status_code, 302)
        page = self.client.get(self.url)
        self.assertEqual(page.context["obligations"][self.b]["open"], Decimal("80.20"))
        self.assertEqual(list(self.order.steps.filter(kind="payment").values_list("pk", "details")), before)

    def test_legacy_numeric_cny_single_match_never_persists_binary_residue(self):
        self.prepare()
        bill = self.keys[self.b][6:]
        for amount, entered, remaining in ((0.1, "", "80.10"), (80.1, "80.10", "0")):
            self.transfer = self.order.steps.create(
                actor=self.owner, kind="payment", details=dict(self.transfer.details, ref=f"OLD-{amount}", amount=amount))
            self.reject(self.split("", "", target_bill=bill, amount_cny="80.100001"))
            self.assertEqual(self.post(self.split("", "", target_bill=bill, amount_cny=entered)).status_code, 302)
            saved = self.order.steps.filter(kind="settle").last()
            self.assertEqual(Decimal(saved.details["amount_cny"]), Decimal(str(amount)))
            page = self.client.get(self.url)
            self.assertEqual(page.context["obligations"][self.b]["open"], Decimal(remaining))

    def test_invalid_distributions_do_not_partially_match(self):
        self.prepare()
        for reason, fields in (
            ("short", self.split("115.05")), ("over", self.split("115.07")),
            ("exceeds A after prior payment", self.split("120.09", "5.01")),
            ("other vendor", self.split("115.06", "", "10.04")),
            ("unknown bill", self.split(share_999999999999="1")),
            ("repeated field", self.split(b=["8.00", "10.04"])),
            ("single choice with amounts", self.split(target_bill=self.keys[self.a][6:])),
            ("override CNY debit", self.split(amount_cny="128.10")),
            ("negative part", self.split("125.11", "-0.01")),
            ("zero part", self.split("125.10", "0")),
        ):
            with self.subTest(reason=reason):
                self.reject(fields)
        self.balances("10.07 120.08 30.03 90.05", "0 80.20 15.20 65.00")

    def test_foreign_payment_uses_documented_cny_total_once(self):
        self.prepare("USD")
        self.reject(self.split())
        self.reject(self.split(amount_cny="125.11"))
        self.assertEqual(self.post(self.split(amount_cny="125.10")).status_code, 302)
        self.balances("115.06 15.09 0 15.09", "10.04 70.16 5.16 65.00", foreign=True)
