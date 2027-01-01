"""Ordinary enterprise home links only to a currently authorized colleague's task list."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_trade_handoff as flow


class HomeTradeTasksTests(EmailVerifiedTestCase):
    base = flow.TradeHandoffTests
    setUpTestData = classmethod(base.setUpTestData.__func__)
    verified_client = base.verified_client
    step_url = base.step_url
    step = base.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.home = reverse("enterprise-home")
        self.tasks = reverse("enterprise-trade-tasks")
        self.member = get_user_model().objects.create_user(username="synthetic-member")
        self.colleague = EmailVerifiedClient()
        self.colleague.force_login(self.member)
        self.order = TradeOrder.objects.create(owner=self.owner, number="Private-734",
                                               customer="Buyer-423", currency="USD", due=flow.day(4))

    def test_only_one_private_list_link_until_final_revocation(self):
        self.assertNotContains(self.colleague.get(self.home), self.tasks)
        self.assertEqual(self.colleague.get(self.tasks).status_code, 403)
        self.step("assign", member=self.member.username, duty="report", method="分配")
        self.step("assign", member=self.member.username, duty="stock", method="分配")
        listing = self.colleague.get(self.tasks)
        self.assertContains(listing, self.order.number)
        self.assertContains(listing, "生产日报")
        self.assertContains(listing, "仓库收发")
        page = self.colleague.get(self.home)
        self.assertContains(page, f'href="{self.tasks}">我的待办</a>', count=1)
        self.assertContains(page, "暂无可访问的登记记录")
        for private in (str(self.order.pk), self.order.number, self.order.customer, self.owner.username,
                        "仓库收发", "生产日报", self.ops, self.shipping, "订单与生产"):
            self.assertNotContains(page, private)
        self.assertNotContains(self.colleague.get(reverse("enterprise-workbench-overview")), self.tasks)
        self.assertEqual(self.colleague.get(self.ops).status_code, 403)
        for origin in ("cross-site", "same-site"):
            self.assertNotContains(self.colleague.get(self.home, HTTP_SEC_FETCH_SITE=origin), self.tasks)
            self.assertEqual(self.colleague.get(self.tasks, HTTP_SEC_FETCH_SITE=origin).status_code, 403)
        self.step("assign", member=self.member.username, duty="report", method="撤回")
        self.assertContains(self.colleague.get(self.home), self.tasks, count=1)
        self.assertNotContains(self.colleague.get(self.tasks), "生产日报")
        self.step("assign", member=self.member.username, duty="stock", method="撤回")
        self.assertNotContains(self.colleague.get(self.home), self.tasks)
        self.assertEqual(self.colleague.get(self.tasks).status_code, 403)

    def test_verified_portal_entries_have_a_return_path_without_extra_access(self):
        home_link = f'href="{self.home}"'
        receive = reverse("enterprise-workflow-handoff-receive")
        self.order.assignments.create(member=self.member, duty="report")
        self.assertContains(self.colleague.get(self.tasks), home_link)
        for client, path in ((self.client, self.tasks), (self.colleague, self.ops),
                             (self.colleague, self.ops + "?report=risks"), (self.colleague, receive)):
            with self.subTest(path=path):
                denial = client.get(path)
                self.assertContains(denial, 'width=device-width', status_code=403)
                self.assertContains(denial, home_link, status_code=403)
                self.assertNotContains(denial, "<form", status_code=403)
                self.assertNotContains(denial, self.order.number, status_code=403)
                self.assertIn("no-store", denial["Cache-Control"])
                self.assertEqual(client.get(self.home).status_code, 200)
        self.order.assignments.all().delete()
        revoked = self.colleague.get(self.tasks)
        self.assertContains(revoked, home_link, status_code=403)
        self.assertContains(revoked, reverse("enterprise-workbench-overview"), status_code=403)

    def test_unassigned_and_unverified_do_not_get_the_entry(self):
        other = get_user_model().objects.create_user(username="synthetic-other")
        self.order.assignments.create(member=other, duty="report")
        self.assertNotContains(self.colleague.get(self.home), self.tasks)
        self.assertEqual(self.colleague.get(self.tasks).status_code, 403)
        plain = Client()
        plain.force_login(other)
        self.assertEqual(plain.get(self.home).status_code, 302)

    def test_registration_survives_assignment_and_registrar_transition(self):
        self.member.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=["add_enterpriseentry", "view_enterpriseentry"]))
        self.order.assignments.create(member=self.member, duty="report")
        page = self.colleague.get(self.home)
        self.assertContains(page, "新增登记")
        self.assertContains(page, "登记历史")
        self.assertContains(page, self.tasks, count=1)
        self.member.groups.add(self.registrar.groups.get(name="工厂登记员"))
        page = self.colleague.get(self.home)
        self.assertContains(page, "新增登记")
        self.assertContains(page, "登记历史")
        self.assertNotContains(page, self.tasks)
        self.assertEqual(self.colleague.get(self.tasks).status_code, 403)

    def test_stale_assignments_never_replace_owner_or_registrar_policy(self):
        for user in (self.owner, self.registrar):
            with self.subTest(user=user.pk):
                self.order.assignments.create(member=user, duty="payment")
                client = EmailVerifiedClient()
                client.force_login(user)
                page = client.get(self.home)
                self.assertNotContains(page, self.tasks)
                self.assertEqual(client.get(self.tasks).status_code, 403)
                for name in ("enterprise-products", "enterprise-orders", "enterprise-workflows"):
                    if user == self.owner:
                        self.assertContains(page, reverse(name))
                    else:
                        self.assertNotContains(page, reverse(name))
