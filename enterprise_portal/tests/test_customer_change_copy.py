"""Same-order design copy must respect the currently linked customer."""
import re
from urllib.parse import urljoin

from django.urls import reverse

from enterprise_portal.models import OwnerCustomerProfile, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer

from . import test_trade_handoff as flow
from .test_repeat_history import ean


class CustomerChangeCopyTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.order = TradeOrder.objects.create(owner=self.owner, number="COPY-01", customer="Same label",
                                               market="Local", currency="CNY", due=flow.day(5))
        self.first, self.second = [Customer.objects.create(display_name=self.order.customer) for _ in range(2)]
        for buyer in (self.first, self.second):
            OwnerCustomerProfile.objects.create(owner=self.owner, customer=buyer)

    def bind(self, buyer):
        self.step("lead", channel="展会", segment="批发商", source="Local", stage="已联系",
                  next_date=flow.day(1), action="Review", buyer_record=buyer.pk)

    def design(self, number):
        private = dict(customer_part=f"Part-{number}", request=f"Buyer-note-{number}",
                       spec=f"Specification-{number}", paper=f"Paper-{number}", print_note=f"Artwork-{number}",
                       sample=f"Sample-{number}", file=f"Instruction-{number}", options=f"Notes-{number}",
                       code=ean(number), carton_code=ean(number + 1000))
        step = self.step("design", item="SKU-001", name="Synthetic ribbon", color="blue", qty=60,
                         per_box=12, **private)
        self.assertEqual({key: step.details[key] for key in private}, private)
        return self.step_url("design") + f"&copy={step.pk}", private

    def history_link(self, expected):
        page = self.client.get(self.step_url("design"))
        self.assertEqual(page.status_code, 200)
        # Decode only escaped separators. HTML text unescape would turn &copy= into ©=.
        links = [urljoin(self.ops, href.replace("&amp;", "&"))
                 for href in re.findall(r'href="([^"]+)"', page.content.decode())]
        self.assertIn(expected, links)
        return expected

    def assert_no_old_prefill(self, link, old):
        revision = self.order.revision
        page = self.client.get(link, follow=True)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)
        self.assertIn(page.status_code, (200, 400, 403, 404, 409))
        # The owner may still see the original history. Inspect only the editable design form.
        form = page.context.get("form") if page.context else None
        values = [field.value() for field in form] if form is not None else []
        editor = re.search(r'<form\b[^>]*\bid="step-form"[^>]*>(.*?)</form>', page.content.decode(), re.S)
        markup = editor.group(1) if editor else ""
        self.assertEqual([key for key, value in old.items() if value in values or value in markup], [])

    def test_first_buyer_link_invalidates_unattributed_design_copy(self):
        link, old = self.design(101)
        self.bind(self.first)
        self.assert_no_old_prefill(link, old)

    def test_saved_copy_link_does_not_follow_a_same_name_buyer_change(self):
        self.bind(self.first)
        link, old = self.design(102)
        link = self.history_link(link)
        self.bind(self.second)
        with self.subTest(current="no replacement"):
            self.assert_no_old_prefill(link, old)
        self.design(105)
        with self.subTest(current="same SKU saved under new buyer"):
            self.assert_no_old_prefill(link, old)

    def test_post_link_current_design_still_copies(self):
        self.bind(self.first)
        self.design(103)
        self.bind(self.second)
        link, current = self.design(104)
        page = self.client.get(self.history_link(link), follow=True)
        self.assertEqual(page.status_code, 200)
        form = page.context["form"]
        self.assertEqual({key: form[key].value() for key in current}, current)
