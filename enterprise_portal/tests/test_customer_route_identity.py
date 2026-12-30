"""Seasonal checks follow verified identity merges, never a shared name, alias or mark."""
from datetime import date

from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import BuyerRoute, OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.customers.service import merge_customers
from workbench.models import Customer, CustomerAlias
from . import test_trade_handoff as flow


class CustomerRouteIdentityTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)

    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.risks = reverse("enterprise-trade-operations") + "?report=risks"
        self.intermediary = Customer.objects.create(display_name="模拟贸易商")
        self.buyer = Customer.objects.create(display_name="模拟终端")
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.detail(self.intermediary)).status_code, 200)

    def detail(self, customer):
        return reverse("enterprise-workbench-customer-detail", args=[customer.pk]) + "?tab=profile"

    def post(self, party, operation, status=302, **fields):
        revision = OwnerCustomerProfile.objects.filter(owner=self.owner, customer=party).values_list(
            "revision", flat=True).first() or 0
        fields.update(operation=operation, revision=revision, csrfmiddlewaretoken=self.client.cookies["csrftoken"].value)
        response = self.client.post(self.detail(party), fields)
        self.assertEqual(response.status_code, status, operation)
        return response

    def link(self, party, buyer, evidence):
        self.post(party, "add_buyer_route", buyer=buyer.pk, confirmed="on", mark="SY25", evidence=evidence)
        return BuyerRoute.objects.get(owner=self.owner, purchaser=party, buyer=buyer)

    def start(self, route, years_ago, season="Winter", day=1):
        self.post(route.purchaser, "start_sample", route_id=route.pk, season=season,
                  started=date(self.today.year - years_ago, 1, day), proof=f"proof-{route.pk}-{season}")
        route.refresh_from_db()
        return route.sample_history[-1]["id"]

    def alerts(self):
        response = self.client.get(self.risks)
        self.assertEqual(response.status_code, 200)
        return [(a["route"].pk, a["season"], a["repeated"]) for a in response.context["seasonal"]]

    def test_current_start_on_merged_buyer_clears_only_its_series_and_void_restores_warning(self):
        previous = Customer.objects.create(display_name="旧终端")
        alias = CustomerAlias.objects.create(customer=previous, raw_text="Synthetic Alias", normalized_text="synthetic alias",
                                             decision=CustomerAlias.Decision.CONFIRMED)
        old = self.link(self.intermediary, previous, "previous-evidence")
        self.start(old, 1)
        self.start(old, 1, "Summer")
        current = self.link(self.intermediary, self.buyer, "current-evidence")
        record = self.start(current, 0, "WINTER")
        before = list(BuyerRoute.objects.values_list("pk", "evidence", "sample_history").order_by("pk"))
        self.assertEqual(len(self.alerts()), 2)
        merge_customers(previous.pk, self.buyer.pk, "Synthetic identity correction")
        alias.refresh_from_db()
        self.assertEqual(alias.customer_id, self.buyer.pk)
        self.assertEqual(self.alerts(), [(old.pk, "Summer", False)])
        self.assertEqual(list(BuyerRoute.objects.values_list("pk", "evidence", "sample_history").order_by("pk")), before)
        self.post(self.intermediary, "void_sample", route_id=current.pk, record_id=record)
        self.assertEqual(self.alerts(), [(old.pk, "Summer", False), (old.pk, "Winter", False)])
        self.post(self.intermediary, "retire_buyer_route", route_id=old.pk)
        self.assertEqual(self.alerts(), [])
        old.refresh_from_db()
        self.assertEqual(old.evidence, "previous-evidence")
        self.assertEqual(len(old.sample_history), 2)

    def test_priority_survives_split_purchaser_history_and_links_to_last_year_evidence(self):
        prior = Customer.objects.create(display_name="旧贸易商")
        older = self.link(prior, self.buyer, "prior-purchase")
        self.start(older, 2, "winter")
        recent = self.link(self.intermediary, self.buyer, "recent-purchase")
        self.start(recent, 1)
        self.assertEqual(self.alerts(), [(recent.pk, "Winter", False)])
        merge_customers(prior.pk, self.intermediary.pk)
        self.assertEqual(self.alerts(), [(recent.pk, "Winter", True)])
        page = self.client.get(self.risks)
        self.assertContains(page, "优先核对 · 连续两年在 1 月启动")
        self.assertContains(page, self.detail(self.intermediary) + f"#samples-{recent.pk}")
        self.assertContains(self.client.get(self.detail(self.intermediary)), f'id="samples-{recent.pk}"')
        self.post(self.intermediary, "retire_buyer_route", route_id=older.pk)
        self.assertEqual(self.alerts(), [(recent.pk, "Winter", False)])

    def test_duplicate_prior_year_after_both_ends_merge_points_to_earliest_actual_start(self):
        alternate = Customer.objects.create(display_name="同一终端旧档")
        agent = Customer.objects.create(display_name="同一贸易商旧档")
        later = self.link(self.intermediary, self.buyer, "later-proof")
        self.start(later, 1, day=15)
        earlier = self.link(agent, alternate, "earlier-proof")
        self.start(earlier, 1, day=3)
        merge_customers(alternate.pk, self.buyer.pk)
        self.assertEqual(len(self.alerts()), 2)
        merge_customers(agent.pk, self.intermediary.pk)
        self.assertEqual(self.alerts(), [(earlier.pk, "Winter", False)])
        self.assertContains(self.client.get(self.risks), f"去年 {self.today.year - 1}-01-03")
        self.post(self.intermediary, "retire_buyer_route", route_id=earlier.pk)
        self.assertEqual(self.alerts(), [(later.pk, "Winter", False)])

    def test_names_aliases_marks_and_reverse_direction_do_not_identify_the_same_relationship(self):
        other = Customer.objects.create(display_name=self.buyer.display_name)
        CustomerAlias.objects.create(customer=other, raw_text="Alias-25", normalized_text="alias-25",
                                     decision=CustomerAlias.Decision.CONFIRMED)
        for label in (self.buyer.display_name, "Alias-25"):
            response = self.post(self.intermediary, "add_buyer_route", 400, buyer=label, evidence="unverified")
            self.assertContains(response, "未找到唯一客户", status_code=400)
        original = self.link(self.intermediary, self.buyer, "direct-evidence")
        self.start(original, 1)
        self.start(self.link(self.intermediary, other, "namesake"), 0)
        self.start(self.link(self.buyer, self.intermediary, "reverse"), 0)
        self.assertEqual(self.alerts(), [(original.pk, "Winter", False)])
        self.assertContains(self.client.get(self.detail(self.buyer)), "direct-evidence")
        self.assertNotContains(self.client.get(self.detail(other)), "direct-evidence")
        merge_customers(self.buyer.pk, self.intermediary.pk)
        self.assertEqual(self.alerts(), [])
        self.assertContains(self.client.get(self.detail(self.intermediary)), "双方已合并")
        self.post(self.intermediary, "start_sample", 409, route_id=original.pk, started=self.today,
                  season="Winter", proof="invalid after merge")

    def test_second_owner_cannot_clear_warning_and_revocation_blocks_stale_write(self):
        link = self.link(self.intermediary, self.buyer, "private-link")
        self.start(link, 1)
        BuyerRoute.objects.create(owner=self.other_owner, purchaser=self.intermediary, buyer=self.buyer,
                                  confirmed=True, evidence="other-owner", sample_history=[
                                      dict(season="Winter", started=self.today.isoformat(), id="peer", proof="peer-proof")])
        self.assertEqual(self.alerts(), [(link.pk, "Winter", False)])
        self.assertNotContains(self.client.get(self.detail(self.intermediary)), "other-owner")
        self.owner.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="workbench", codename__in=["view_customer", "view_customeralias"]))
        self.owner.groups.clear()
        self.assertEqual(self.client.get(self.risks).status_code, 403)
        page = self.client.get(self.detail(self.intermediary))
        for text in ("private-link", "other-owner", "buyer-routes", "proof-"):
            self.assertNotContains(page, text)
        self.post(self.intermediary, "retire_buyer_route", 403, route_id=link.pk)
        link.refresh_from_db()
        self.assertTrue(link.active)
        self.assertEqual(len(link.sample_history), 1)
