"""Owner-only packaging history on the design form. All orders are synthetic."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.html import parse_html
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeAssignment, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_owner_supplier_quotes as fixtures


def choosers(element):
    if "data-repeat-packing" in dict(getattr(element, "attributes", ())):
        yield str(element)
    for child in getattr(element, "children", ()):
        yield from choosers(child)


class RepeatPackingTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixtures.OwnerSupplierQuoteTests.setUpTestData.__func__)

    def order(self, number, *, owner=None, customer="模拟蓝港", market="日本"):
        return TradeOrder.objects.create(
            owner=owner or self.owner, number=number, customer=customer,
            market=market, currency="CNY", due=timezone.localdate() + timedelta(days=20),
        )

    def design(self, order, marker, item="SKU-RB", per_box=20):
        TradeStep.objects.create(order=order, actor=order.owner, kind="design", details=dict(
            item=item, name="模拟缎带", color="蓝", paper="纸管-" + marker, print_note="唛头-" + marker,
            per_box=per_box, qty=873651, price="8192.71", sample="private-sample.png",
            file="private-instructions.pdf", request="private-request", spec="private-spec",
            code="6901234567892", carton_code="4006381333931",
        ))

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)
        previous = self.order("PREV-101")
        self.design(previous, "替换前", per_box=317)
        self.design(previous, "另一款", item="SKU-ALT")
        self.design(previous, "新版", per_box=379)
        self.current = self.order("CURRENT-201")
        self.design(self.current, "本单", item="SKU-CURRENT")

    def page(self, route="enterprise-trade-operations"):
        response = self.client.get(reverse(route), {"order": self.current.pk, "tab": "design"})
        self.assertEqual(response.status_code, 200)
        return list(choosers(parse_html(response.content.decode())))

    def test_latest_per_order_and_item_only_and_no_unrelated_fields(self):
        self.design(self.order("PREV-102"), "另单")
        self.design(self.order("OTHER-OWNER", owner=self.other_owner), "其他老板")
        self.design(self.order("OTHER-CUSTOMER", customer="模拟星河"), "其他客户")
        self.design(self.order("OTHER-MARKET", market="英国"), "其他市场")
        chooser, = self.page()
        self.assertEqual(chooser.count('<option '), 3)
        for value in ("PREV-101", "PREV-102", "SKU-RB", "SKU-ALT", "纸管-新版", "唛头-新版",
                      "379", "纸管-另一款", "纸管-另单"):
            self.assertIn(value, chooser)
        for value in ("替换前", "317", "OTHER-OWNER", "OTHER-CUSTOMER", "OTHER-MARKET",
                      "其他老板", "其他客户", "其他市场", "CURRENT-201", "SKU-CURRENT", "纸管-本单",
                      "private-", "873651", "8192.71", "6901234567892", "4006381333931"):
            self.assertNotIn(value, chooser)

    def test_assigned_design_member_has_no_history(self):
        staff = get_user_model().objects.create_user(username="packing-member")
        TradeAssignment.objects.create(order=self.current, member=staff, duty="design")
        self.client.force_login(staff)
        self.assertEqual(self.page("enterprise-trade-tasks"), [])

    def test_many_orders_do_not_trigger_per_order_queries(self):
        self.page()  # Warm the template cache.
        with CaptureQueriesContext(connection) as small:
            self.assertEqual(len(self.page()), 1)
        for index in range(12):
            self.design(self.order(f"BULK-{index}"), f"批次-{index}")
        with CaptureQueriesContext(connection) as large:
            self.assertEqual(len(self.page()), 1)
        self.assertLessEqual(len(large), len(small) + 2)
