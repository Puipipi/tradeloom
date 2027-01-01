"""Through the existing owner CRM detail endpoint, using synthetic evidence only."""
from datetime import timedelta
from uuid import uuid4

from django.contrib.auth.models import Permission, User
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import Customer, ProspectCompany, ProspectSearch


SITE = "https://north-ribbon.example"
NAME = "North Ribbon Sample Ltd"
PROFILE = dict(status="lead", name_en=NAME, tax_id="TEST-4275", website=SITE,
               main_email="office@north-ribbon.example", country="模拟市场")
LINE = dict(kind="bill", reference="BL-008", line=1, issued="2024-01-02", source="合成提单第 2 页",
            buyer=NAME, buyer_tax="TEST-4275", proof="模拟登记摘录第 3 页与合同抬头一致",
            shipper="模拟出运公司", product="缎带 12 mm", origin="中国", quantity="1200.5", unit="卷",
            authorized="on")


def _candidate(owner, email, *, name=NAME, site=SITE, source=SITE):
    search = ProspectSearch.objects.create(owner_key=str(owner.pk), criteria=uuid4().hex + uuid4().hex,
                                           mode="retailer", product="缎带", market="模拟市场")
    return ProspectCompany.objects.create(
        search=search, identity=uuid4().hex, name=name, website=site,
        evidence=[dict(kind="contact", quote=email, url=source + "/contact")],
    )


@transaction.atomic
def make_review_example(owner):
    """Seed only an isolated test database. Return the profile path for a visual review."""
    client = EmailVerifiedClient()
    client.force_login(owner)
    customer = Customer.objects.create(display_name="北岸样品商行（演示）")
    url = reverse("enterprise-workbench-customer-detail", args=[customer.pk]) + "?tab=profile"
    _candidate(owner, "buying@north-ribbon.example", site=SITE + "/")

    def submit(op, **data):
        profile = OwnerCustomerProfile.objects.filter(owner=owner, customer=customer).first()
        result = client.post(url, dict(data, operation=op, revision=profile.revision if profile else 0))
        if result.status_code != 302 or not result.url.startswith(url):
            raise AssertionError((op, result.status_code))
        return OwnerCustomerProfile.objects.get(owner=owner, customer=customer)

    submit("save_profile", **PROFILE)
    for changes in [
        {},
        dict(kind="purchase", reference="PO-17", source="合成采购单第 1 页", shipper="",
             supplier="模拟织造厂", supplier_proof="订单卖方栏", price="2.40", currency="USD"),
        dict(kind="purchase", reference="PO-18", issued="2024-02-01", source="合成采购单第 2 页",
             shipper="", quantity="330", price="2.60", currency="usd", origin="印度"),
        dict(kind="plan", plan_year=2025, reference="PLAN-25", quantity="9200",
             source="客户合成年度计划第 1 页", shipper="", origin=""),
        dict(kind="declaration", reference="DEC-09", source="合成报关单第 3 页", origin=""),
    ]:
        profile = submit("add_procurement", **{**LINE, **changes})
        if changes.get("kind") != "declaration":
            submit("confirm_procurement", record_id=profile.details["procurement"][-1]["id"], checked="yes")
    return url + "#customer-procurement"


class ProcurementTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_superuser("procurement-owner")
        cls.other = User.objects.create_superuser("procurement-other")
        cls.buyer = Customer.objects.create(display_name="共享企业名称")
        cls.path = reverse("enterprise-workbench-customer-detail", args=[cls.buyer.pk]) + "?tab=profile"
        OwnerCustomerProfile.objects.create(owner=cls.owner, customer=cls.buyer, details=PROFILE)

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def profile(self):
        return OwnerCustomerProfile.objects.get(owner=self.owner, customer=self.buyer)

    def post(self, op, expected_status=302, **fields):
        payload = dict(operation=op, revision=self.profile().revision)
        payload.update(fields)
        result = self.client.post(self.path, payload)
        self.assertEqual(result.status_code, expected_status, (op, fields))
        if expected_status == 302 and op.endswith("_procurement"):
            self.assertEqual(result.url, self.path + "#customer-procurement")
        return result

    def add(self, **changes):
        self.post("add_procurement", **{**LINE, **changes})
        return self.profile().details["procurement"][-1]["id"]

    def confirm(self, **changes):
        key = self.add(**changes)
        self.post("confirm_procurement", record_id=key, checked="yes")
        return key

    def test_visual_fixture_combines_local_leads_review_and_separate_sources(self):
        path = make_review_example(self.owner)
        page = self.client.get(path)
        self.assertContains(page, "buying@north-ribbon.example")
        self.assertContains(page, 'data-testid="procurement-add"')
        self.assertContains(page, "待核对 · 报关单 DEC-09")
        self.assertContains(page, "采购单日期间隔 30 天")
        self.assertContains(page, "2.4–2.6 USD/卷")
        self.assertContains(page, "已录 1530.5 卷")
        self.assertContains(page, "PLAN-25 · 9200 卷")
        self.assertEqual(page.context["procurement_count"], 4)
        groups = {g["kind"]: g for g in page.context["procurement_groups"]}
        self.assertEqual(groups["客户年度计划"]["year"], 2025)
        self.assertEqual(groups["客户年度计划"]["total"], "")
        self.assertEqual(groups["提单"]["suppliers"], [])
        self.assertEqual(groups["客户采购单"]["suppliers"], [("模拟织造厂", 1)])
        self.assertEqual(groups["客户采购单"]["months"], [(1, 1), (2, 1)])
        self.assertEqual(set(groups["客户采购单"]["origins"]), {("中国", 1), ("印度", 1)})
        self.assertEqual(set(groups), {"提单", "客户年度计划", "客户采购单"})

    def test_single_row_pending_review_stale_duplicate_and_withdrawal(self):
        key = self.add(source="<script>test()</script>")
        page = self.client.get(self.path)
        self.assertContains(page, "&lt;script&gt;test()&lt;/script&gt;")
        self.assertNotContains(page, 'data-testid="procurement-summary"')
        self.post("confirm_procurement", 409, record_id=key)
        self.post("confirm_procurement", 409, record_id=key, checked="yes", revision=1)
        self.post("confirm_procurement", 400, record_id=key, checked="yes", quantity="9")
        self.post("confirm_procurement", record_id=key, checked="yes")
        self.post("confirm_procurement", 409, record_id=key, checked="yes")
        self.post("add_procurement", 400, **dict(LINE, reference=" ｂｌ-008 "))
        self.assertContains(self.client.get(self.path), "已录 1200.5 卷")
        self.post("withdraw_procurement", record_id=key, checked="yes")
        self.post("confirm_procurement", 409, record_id=key, checked="yes")
        self.confirm(quantity="12")
        page = self.client.get(self.path)
        self.assertContains(page, "已撤回 · 提单")
        self.assertEqual(page.context["procurement_groups"][0]["total"], "12")
        self.assertEqual(len(self.profile().details["procurement"]), 2)
        self.assertFalse(self.profile().grade)

    def test_no_aggregate_anonymous_inference_or_missing_evidence(self):
        for changes in [
            dict(kind="country"), dict(kind="inferred"), dict(kind="anonymous"), dict(kind="forwarder"),
            dict(authorized=""), dict(authorized="off"), dict(buyer="To Order"), dict(buyer_tax="TEST-4276"),
            dict(buyer="共享企业名称乙"), dict(buyer_tax=""), dict(proof="未知"), dict(source=""),
            dict(shipper=""), dict(shipper="REDACTED"), dict(reference="N/A"), dict(supplier="模拟工厂"),
            dict(source="UN Comtrade 数据"), dict(proof="由国别统计推断"), dict(source="DataWeb"),
            dict(proof="仅货代代收"), dict(supplier="模拟公司", supplier_proof="仅凭出货人推测"),
            dict(supplier_proof="推断"), dict(quantity="-1"), dict(unit=""), dict(currency="USD"),
            dict(price="200"), dict(price="0", currency="USD"), dict(quantity="NaN"), dict(line=0),
            dict(plan_year=2030), dict(kind="plan"), dict(issued=(timezone.localdate() + timedelta(days=1)).isoformat()),
            dict(operation2="confirm_procurement"), dict(state="confirmed"), dict(reference=["first", "second"]),
        ]:
            with self.subTest(changes=changes):
                self.post("add_procurement", 400, **{**LINE, **changes})
        self.assertEqual(self.profile().revision, 1)
        self.assertNotIn("procurement", self.profile().details)

    def test_profile_identity_and_archiving(self):
        self.confirm()
        self.post("save_profile", **dict(PROFILE, notes="仍然保存"))
        self.assertEqual(self.client.get(self.path).context["procurement_count"], 1)
        key = self.add(line=2)
        self.post("save_profile", **dict(PROFILE, tax_id="NEW-999"))
        self.post("confirm_procurement", 409, checked="yes", record_id=key)
        page = self.client.get(self.path)
        self.assertContains(page, "法人资料不符，已排除", count=2)
        self.assertEqual(page.context["procurement_count"], 0)
        self.post("archive_profile", confirm="yes")
        self.post("withdraw_procurement", 409, checked="yes", record_id=key)
        self.post("add_procurement", 409, **LINE)
        self.assertNotContains(self.client.get(self.path), 'data-testid="procurement-add"')

    def test_owner_reader_and_homonymous_customer_boundaries(self):
        key = self.confirm()
        peer = Customer.objects.create(display_name=self.buyer.display_name)
        OwnerCustomerProfile.objects.create(owner=self.owner, customer=peer, details=dict(PROFILE, tax_id="TEST-6999"))
        peer_url = reverse("enterprise-workbench-customer-detail", args=[peer.pk]) + "?tab=profile"
        self.assertNotContains(self.client.get(peer_url), "BL-008")
        self.assertEqual(self.client.post(peer_url, dict(LINE, operation="add_procurement", revision=1)).status_code, 400)
        decision = dict(operation="withdraw_procurement", revision=1, record_id=key, checked="yes")
        self.assertEqual(self.client.post(peer_url, decision).status_code, 409)
        OwnerCustomerProfile.objects.create(owner=self.other, customer=self.buyer, details=PROFILE)
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(self.path), "BL-008")
        self.assertEqual(self.client.post(self.path, decision).status_code, 409)
        reader = User.objects.create_user("procurement-reader")
        reader.user_permissions.add(*Permission.objects.filter(content_type__app_label="workbench",
                                                               codename__in=["view_customer", "view_customeralias"]))
        self.client.force_login(reader)
        self.assertNotContains(self.client.get(self.path), "采购与货源核对")
        self.assertEqual(self.client.post(self.path, decision).status_code, 403)
        self.assertEqual(self.profile().details["procurement"][0]["state"], "confirmed")

    def test_leads_require_own_search_name_site_and_same_host_fact(self):
        _candidate(self.owner, "good@north-ribbon.example")
        _candidate(self.owner, "good@north-ribbon.example")
        _candidate(self.other, "private@north-ribbon.example")
        _candidate(self.owner, "homonym@bad.example", site="https://bad.example")
        _candidate(self.owner, "other@north-ribbon.example", name="Other Buyer")
        _candidate(self.owner, "third@bad.example", source=SITE + ".bad.example")
        page = self.client.get(self.path)
        self.assertContains(page, "good@north-ribbon.example", count=1)
        for excluded in ("private@", "homonym@", "other@", "third@"):
            self.assertNotContains(page, excluded)
        self.assertEqual(self.profile().contacts, [])
        self.assertEqual(page.context["procurement_count"], 0)
        self.post("save_profile", **dict(PROFILE, name_en="Anonymous"))
        _candidate(self.owner, "unnamed@north-ribbon.example", name="Anonymous")
        self.assertNotContains(self.client.get(self.path), "unnamed@")
        self.post("add_procurement", 400, **dict(LINE, buyer="Anonymous"))

    def test_units_prices_and_partial_history_are_not_extrapolated(self):
        self.confirm(price="2.13", currency="USD")
        self.confirm(line=2, quantity="0.5", price="3.27", currency="EUR")
        self.confirm(line=3, quantity="14", unit="箱")
        self.confirm(line=4, quantity="", unit="")
        self.confirm(line=5, issued="2023-01-01")
        self.confirm(line=6, product="棉绳")
        groups = self.client.get(self.path).context["procurement_groups"]
        self.assertEqual(len(groups), 5)
        group = next(g for g in groups if g["count"] == 2)
        self.assertEqual(group["total"], "1201")
        self.assertEqual(group["prices"], [("EUR", "3.27", "3.27"), ("USD", "2.13", "2.13")])
        self.assertEqual(group["months"], [(1, 1)])
        self.assertIsNone(group["interval"])
        self.assertEqual(next(g for g in groups if not g["unit"])["total"], "")
