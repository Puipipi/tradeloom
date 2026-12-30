"""Owner-directory alternatives and delivery checks with synthetic cards."""
from django.urls import reverse

from enterprise_portal.models import TradeContact
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.tests import test_trade_handoff as workflow


class SupplyChoiceTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(workflow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = workflow.TradeHandoffTests.verified_client
    step = workflow.TradeHandoffTests.step
    step_url = workflow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        workflow.TradeHandoffTests.pricing_case(self)
        self.directory = self.ops + "?directory=suppliers"
        self.url = self.directory + f"&order={self.order.pk}"

    def register(self, name, main, backups, status="合作中"):
        data = dict(label=name, specialty="模拟规格", source="模拟展会", status=status, person="模拟经办",
                    settlement="月结", main_items=main, backups=backups, csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        return TradeContact.objects.get(owner=self.owner, kind="suppliers", label=name)

    def search(self, material):
        return self.client.get(self.ops, dict(directory="suppliers", order=self.order.pk, material=material))

    def test_exact_specification_and_explicit_choice_are_owner_bound(self):
        self.register("主供厂", "AA 12mm\nAA 12mm 白", "AA 120mm")
        backup = self.register("备供厂", "AA 120mm", "aa   12MM")
        self.register("相近规格厂", "AA 12mm 白\nAA 12mm+线", "AA 12mm_白")
        inactive = self.register("暂停厂", "AA 12mm", "", "暂停合作")
        revision = self.order.revision
        page = self.search(" AA　12mm ")
        self.assertEqual({card.label for card in page.context["page"]}, {"主供厂", "备供厂", "暂停厂"})
        self.assertContains(page, "已有主供和备供")
        self.assertContains(page, "带回比价", count=2)
        self.assertNotContains(page, f"vendor={inactive.pk}")
        for spec in ("AA 12mm+", "AA 12mm%", "AA 12mm_", "AA 12", "AA 1mm"):
            with self.subTest(spec=spec):
                self.assertEqual(self.search(spec).context["page"].paginator.count, 0)
        self.assertEqual(self.search("AA 12mm+线").context["page"].paginator.count, 1)
        offer = self.step_url("offer") + "&vendor="
        self.assertEqual(self.client.get(offer + str(backup.pk)).context["form"]["vendor"].value(), "备供厂")
        self.assertContains(self.client.get(offer + str(inactive.pk)), "这条资料当前不可选")
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(self.url).status_code, 404)
        self.assertEqual(peer.get(self.directory + f"&edit={backup.pk}").status_code, 404)
        self.assertNotContains(peer.get(self.ops, dict(directory="suppliers", material="AA 12mm")), "备供厂")
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)
        self.assertFalse(self.order.steps.filter(kind__in=["material", "offer"]).exists())

    def test_partial_card_edit_preserves_roles_until_explicitly_cleared(self):
        card = self.register("固定厂", "AA 12mm", "AA 120mm")
        original = list(card.supplies.order_by("pk").values_list("pk", flat=True))
        url = self.url + f"&edit={card.pk}"
        changes = dict(label=card.label, specialty=card.specialty, source=card.source,
                       status="暂停合作", person="新经办", csrfmiddlewaretoken=self.csrf, version=1)
        self.assertEqual(self.client.post(url, changes).status_code, 302)
        card.refresh_from_db()
        self.assertEqual(card.supplier.person, "新经办")
        self.assertEqual(list(card.supplies.order_by("pk").values_list("pk", flat=True)), original)
        self.assertEqual((card.supplier.settlement, list(card.supplies.order_by("pk").values_list("material", "primary"))),
                         ("月结", [("AA 12mm", True), ("AA 120mm", False)]))
        self.assertContains(self.search("AA 12mm"), "没有可比价的主供或备供")
        self.assertContains(self.client.post(url, dict(changes, version=2, backups="aa 12MM")), "只登记一次")
        self.assertEqual(self.client.post(url, dict(changes, version=2, backups="", settlement="")).status_code, 302)
        card.refresh_from_db()
        self.assertEqual(card.supplier.settlement, "")
        self.assertEqual(list(card.supplies.values_list("material", "primary")), [("AA 12mm", True)])

    def test_unavailable_or_overdue_supplier_offer_does_not_replace_buyer_choice(self):
        self.register("甲", "AA 12mm", "")
        self.register("乙", "", "AA 12mm")
        fields = dict(item="A", position="备选", reference="模拟", unit="码", tax="含税含运",
                      price=2, moq=100, need=200, extra=0, quality="稳定", priority="价格")
        blocked = self.step("offer", vendor="甲", delivery_status="impossible", lead=2, **fields)
        late = self.step("offer", vendor="甲", delivery_status="possible", lead=15, **fields)
        backup = self.step("offer", vendor="乙", delivery_status="possible", lead=2, **fields)
        self.assertIn("无法按期交货", blocked.details["result"])
        self.assertIn("交货天数超过", late.details["result"])
        form = self.client.get(self.step_url("cost")).context["form"]
        candidates = dict(form.fields["offer"].choices)
        self.assertNotIn(str(blocked.pk), candidates)
        self.assertNotIn(str(late.pk), candidates)
        self.assertIn(str(backup.pk), candidates)
        # The ordinary order form pre-fills a sole candidate without saving.
        self.assertEqual(form["offer"].value(), str(backup.pk))
        second = self.step("offer", vendor="丙", delivery_status="possible", lead=3, **fields)
        form = self.client.get(self.step_url("cost")).context["form"]
        self.assertIn(str(second.pk), dict(form.fields["offer"].choices))
        self.assertFalse(form["offer"].value())
        self.assertFalse(self.order.steps.filter(kind__in=["material", "cost"]).exists())
