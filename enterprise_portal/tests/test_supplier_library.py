"""Supplier cards, date reminders and replacing a selected source without rewriting orders."""
from datetime import timedelta

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import TradeContact
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_supply_choices as choices, test_trade_handoff as flow


class SupplierLibraryTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    register = choices.SupplyChoiceTests.register
    search = choices.SupplyChoiceTests.search

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        flow.TradeHandoffTests.pricing_case(self)
        self.url = self.ops + f"?directory=suppliers&order={self.order.pk}"
        self.today = timezone.localdate()
        self.card = dict(label="模拟厂", specialty="织带", source="模拟店铺 1008", status="合作中", channel="1688",
                         registration="TEST-001", qualification="试样证件 Q100", person="测试经办", reach="模拟分机",
                         settlement="样品月结", address="模拟园区", availability="只接试单", area="测试地区", notes="旧备注",
                         license_until=self.today.isoformat(), qualification_until=(self.today + timedelta(days=30)).isoformat(),
                         main_items="AA 12mm", backups="BB 5mm", csrfmiddlewaretoken=self.csrf)

    def create_card(self, **extra):
        fields = dict(self.card, **extra)
        self.assertEqual(self.client.post(self.url, fields).status_code, 302)
        return TradeContact.objects.get(owner=self.owner, label=fields["label"])

    def modify(self, card, **extra):
        fields = dict(label=card.label, specialty=card.specialty, source=card.source,
                      status=card.status, version=card.version, csrfmiddlewaretoken=self.csrf)
        response = self.client.post(self.url + f"&edit={card.pk}", dict(fields, **extra))
        self.assertEqual(response.status_code, 302)
        card.refresh_from_db()

    def test_channel_search_and_date_limits(self):
        early = self.create_card()
        later = self.create_card(label="远期厂", channel="行业渠道", license_until="",
                                 qualification_until=(self.today + timedelta(days=31)).isoformat())
        page = self.client.get(self.url + "&attention=1")
        self.assertEqual(list(page.context["page"]), [early])
        self.assertContains(page, "营业执照今日到期")
        self.assertContains(page, "资质30 天内到期")
        self.assertContains(page, "只接试单")
        self.assertContains(page, "模拟店铺 1008")
        self.assertContains(self.client.get(self.url + "&q=行业渠道"), later.label)
        for key in ("person", "reach", "registration", "settlement", "address", "qualification", "source", "availability"):
            with self.subTest(key=key):
                self.assertEqual(self.client.get(self.url + "&q=" + self.card[key]).context["page"].paginator.count, 2)
        peer, _ = self.verified_client(self.other_owner)
        self.assertNotContains(peer.get(self.ops + "?directory=suppliers&attention=1"), early.label)
        self.modify(early, qualification_until=(self.today - timedelta(days=1)).isoformat())
        self.assertContains(self.search("AA 12mm"), "资质已过期")
        self.assertEqual((early.notes, early.area, early.supplier.channel, early.supplier.license_until),
                         ("旧备注", "测试地区", "1688", self.today))
        self.assertEqual(early.status, "合作中")
        self.assertContains(self.client.get(self.step_url("offer") + f"&vendor={early.pk}"), "资质已过期")

    def test_dates_require_evidence_and_stale_edit_is_not_saved(self):
        for field in ("registration", "qualification"):
            self.assertContains(self.client.post(self.url, dict(self.card, **{field: ""})), "请登记对应证照依据")
        self.assertEqual(self.client.post(self.url, dict(self.card, channel=["1688", "行业渠道"])).status_code, 403)
        self.assertFalse(TradeContact.objects.filter(owner=self.owner).exists())
        card = self.create_card()
        self.modify(card, status="暂停合作")
        stale = self.client.post(self.url + f"&edit={card.pk}", dict(self.card, version=1))
        self.assertContains(stale, "资料已更新")
        self.assertContains(stale, 'name="version" value="1"')
        card.refresh_from_db()
        self.assertEqual(card.status, "暂停合作")
        self.assertEqual(card.supplier.qualification_until, self.today + timedelta(days=30))

    def offer(self, card):
        url = self.step_url("offer") + f"&vendor={card.pk}&supply_for=AA%2012mm"
        page = self.client.get(url)
        self.assertContains(page, f'name="vendor_version" value="{card.version}"')
        return url, dict(item="A", vendor=card.label, vendor_version=card.version, revision=self.order.revision,
                         position=page.context["form"]["position"].value(), csrfmiddlewaretoken=self.csrf,
                         reference="试价", unit="码", tax="含税含运", price=2, moq=100, need=200, extra=0,
                         quality="稳定", priority="价格", delivery_status="possible", lead=2)

    def test_replace_after_pause_and_reject_stale_selection(self):
        card = self.create_card()
        self.register("主供二", "AA 12mm", "")
        backup = self.register("备选甲", "AA 120mm", "AA 12mm")
        for name in ("乙", "丙"):
            self.register(name, "", "AA 12mm")
        self.register("旁款", "AA 120mm", "")
        self.assertContains(self.search("AA 12mm"), "可选主供 2 家，备供 3 家，暂停 0 家")
        url, data = self.offer(card)
        self.assertEqual(data["position"], "固定")
        self.assertEqual(self.client.post(url, data).status_code, 302)
        self.order.refresh_from_db()
        old = self.order.steps.get(kind="offer")
        snapshot = old.details.copy()
        self.assertEqual((snapshot["supplier_card"], snapshot["supplier_version"]), (str(card.pk), 1))
        url, data = self.offer(card)
        self.modify(card, status="暂停合作")
        self.assertContains(self.client.post(url, data), "供应商已暂停合作")
        self.assertContains(self.search("AA 12mm"), "可选主供 1 家，备供 3 家，暂停 1 家")
        self.modify(card, status="合作中")
        self.assertContains(self.client.post(url, data), "请回名录重选")
        listing = self.client.get(self.ops, {"vendor": backup.pk, "supply_for": "AA 12mm", "q": self.order.number})
        self.assertContains(listing, 'name="supply_for" value="AA 12mm"')
        self.assertIn("&supply_for=AA+12mm", listing.context["params"])
        url, data = self.offer(backup)
        self.assertEqual(data["position"], "备选")
        self.assertContains(self.client.post(url, dict(data, vendor="旁款")), "请回名录重选")
        self.assertContains(self.client.post(url, dict(data, vendor_version="")), "请回名录重选")
        self.assertContains(self.client.post(url.replace("12mm", "13mm"), data), "材料规格不匹配")
        self.assertEqual(self.client.post(url, data).status_code, 302)
        old.refresh_from_db()
        self.assertEqual(old.details, snapshot)
        new = self.order.steps.filter(kind="offer").exclude(pk=old.pk).get()
        self.assertEqual((new.details["supplier_card"], new.details["supplier_primary"],
                          new.details["supplier_material"]), (str(backup.pk), False, "AA 12mm"))
