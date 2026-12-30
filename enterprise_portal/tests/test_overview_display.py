"""The owner can show stage presence without sharing the private workbench."""
from datetime import date
from html import unescape
import re

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.messages.storage.cookie import CookieStorage
from django.http import HttpResponse
from django.test import Client, RequestFactory
from django.urls import reverse

from enterprise_portal.models import TradeAssignment, TradeOrder, TradeStep
from enterprise_portal.policy import ui_policy_snapshot
from enterprise_portal.testing import EmailVerifiedTestCase


class OverviewDisplayTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owners, _ = Group.objects.get_or_create(name="企业老板")
        cls.owners.permissions.set(Permission.objects.filter(
            content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"),
        ))
        cls.owner = get_user_model().objects.create_user(
            "hidden-owner", pk=72140861, first_name="PrivateFirstName", email="private-owner@example.test")
        cls.peer = get_user_model().objects.create_user("hidden-peer")
        cls.owners.user_set.add(cls.owner, cls.peer)
        cls.home = reverse("enterprise-workbench-overview")
        cls.ops = reverse("enterprise-trade-operations")
        cls.url = cls.ops + "?report=display&scope=overview"

    def setUp(self):
        super().setUp()
        self.client.force_login(self.owner)

    def test_owner_desktop_overview_links_to_private_page(self):
        response = self.client.get(self.home)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(f'href="{self.url}"' in unescape(response.content.decode()), "Missing privacy link")

    def test_heading_return_link_and_no_storage_or_referrer(self):
        response = self.client.get(self.url, HTTP_SEC_FETCH_SITE="same-origin")
        self.assertEqual(response.status_code, 200)
        body = unescape(response.content.decode())
        with self.subTest(check="heading"):
            self.assertTrue(re.search(r"<h[1-6]\b[^>]*>\s*工作总览 · 隐私展示\s*</h[1-6]>", body))
        with self.subTest(check="return"):
            self.assertTrue(f'href="{self.home}"' in body)
            self.assertEqual(len(re.findall(r"<a\b", body)), 1)
            self.assertEqual(body.count("data-tl-panel-home"), 1)
            self.assertRegex(body, r'(?s)<details>\s*<summary>退出隐私展示</summary>\s*<p>[^<]*</p>\s*'
                                   r'<a href="[^"]+" data-tl-panel-home="1">[^<]+</a>\s*</details>')
        with self.subTest(check="cache"):
            self.assertIn("no-store", response.get("Cache-Control", ""))
        with self.subTest(check="referrer"):
            self.assertEqual(response.get("Referrer-Policy"), "no-referrer")

    def test_only_an_unambiguous_full_page_get_is_allowed(self):
        for url in (self.url + "&q=", self.url + "&order=bad", self.url + "&report=display",
                    self.ops + "?scope=overview", self.url + "&scope=overview", self.ops + "?report=display",
                    self.url + "&report=practice", self.ops + "?report=practice&report=display&scope=overview",
                    reverse("enterprise-trade-shipping") + "?report=display&scope=overview",
                    reverse("enterprise-trade-tasks") + "?report=display&scope=overview"):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)
        for panel in ("", ui_policy_snapshot(self.owner)["ui_revision"]):
            with self.subTest(panel=bool(panel)):
                self.assertEqual(self.client.get(self.url, HTTP_X_TRADELOOM_PANEL=panel).status_code, 403)
        for site in ("same-site", "cross-site"):
            with self.subTest(site=site):
                self.assertEqual(self.client.get(self.url, HTTP_SEC_FETCH_SITE=site).status_code, 403)
        self.assertEqual(self.client.post(self.url, {}).status_code, 403)

    def test_verification_and_current_owner_grants_are_required(self):
        plain = Client()
        plain.force_login(self.owner)
        self.assertEqual(plain.get(self.url).status_code, 403)
        for missing in ("view_business_data", "view_all_enterpriseentry"):
            grant = self.owners.permissions.get(codename=missing)
            self.owners.permissions.remove(grant)
            with self.subTest(missing=missing):
                self.assertEqual(self.client.get(self.url).status_code, 403)
                self.assertNotContains(self.client.get(self.home), "?report=display&amp;scope=overview")
            self.owners.permissions.add(grant)
        for role in ("工厂登记员", "服务运维员"):
            group, _ = Group.objects.get_or_create(name=role)
            self.owner.groups.add(group)
            self.client.force_login(self.owner)
            with self.subTest(role=role):
                self.assertEqual(self.client.get(self.url).status_code, 403)
            self.owner.groups.remove(group)

    def order(self, owner, marker):
        return TradeOrder.objects.create(owner=owner, number="Order-" + marker, customer="Buyer-" + marker,
                                         market="Market-" + marker, currency="EUR", due=date(2032, 4, 19))

    def test_assigned_member_cannot_get_an_owner_display_through_tasks(self):
        member = get_user_model().objects.create_user("assigned-member")
        member.user_permissions.add(*self.owners.permissions.all())
        TradeAssignment.objects.create(order=self.order(self.owner, "Assigned"), member=member, duty="payment")
        self.client.force_login(member)
        tasks = reverse("enterprise-trade-tasks")
        self.assertEqual(self.client.get(tasks).status_code, 200)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.get(tasks + "?report=display&scope=overview").status_code, 403)

    def page(self):
        result = self.client.get(self.url)
        self.assertEqual(result.status_code, 200)
        return unescape(result.content.decode())

    def test_flags_belong_to_owner_and_never_reveal_counts(self):
        def flags(body):
            return re.findall(r">\s*(有记录|暂无记录)\s*<", body)

        empty = self.page()
        peer = self.order(self.peer, "PeerOnly")
        peer.steps.create(actor=self.peer, kind="contract", details={
            "amount": "7500", "deposit": "0", "balance_date": "2032-04-11"})
        peer_page = self.page()
        self.assertEqual(flags(peer_page), flags(empty))
        self.assertFalse("PeerOnly" in peer_page)
        own = self.order(self.owner, "OwnOnly")
        before = self.page()
        own.steps.create(actor=self.owner, kind="contract", details={
            "amount": "500", "deposit": "0", "balance_date": "2032-04-11"})
        after = self.page()
        self.assertIn("暂无记录", flags(after))
        self.assertGreater(flags(after).count("有记录"), flags(before).count("有记录"))
        own.steps.create(actor=self.owner, kind="payment", details={
            "direction": "客户到账", "amount": "65", "day": "2031-09-20", "ref": "Hidden-A"})
        paid = self.page()
        another = self.order(self.owner, "Another")
        another.steps.create(actor=self.owner, kind="contract", details={
            "amount": "750", "deposit": "0", "balance_date": "2032-04-11"})
        another.steps.create(actor=self.owner, kind="payment", details={
            "direction": "客户到账", "amount": "98", "day": "2031-09-19", "ref": "Hidden-B"})
        self.assertEqual(self.page(), paid)
        self.assertEqual(TradeStep.objects.count(), 5)

    def test_no_identifiers_private_values_or_queued_messages_anywhere_in_markup(self):
        order = self.order(self.owner, "SecretOrder")
        order.steps.create(actor=self.owner, kind="contract", details={
            "amount": "24500", "deposit": "0", "balance_date": "2032-04-11"})
        step = order.steps.create(pk=813249567, actor=self.owner, kind="payment", details={
            "direction": "客户到账", "amount": "23891.371245", "day": "2031-09-20",
            "note": "</b><b>PrivateNote", "vendor": "PrivateVendor", "ref": "PrivateBankRef",
            "result": "PrivateResult", "operator": "PrivateOperator"})
        flash = "PrivateFlashMessage"
        storage = CookieStorage(RequestFactory().get(self.home))
        storage.add(messages.WARNING, flash)
        queued = HttpResponse()
        storage.update(queued)
        self.client.cookies.update(queued.cookies)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertIn(flash, [str(m) for m in messages.get_messages(response.wsgi_request)])
        body = unescape(response.content.decode())
        for secret in (self.owner.username, self.owner.first_name, self.owner.email, str(self.owner.pk),
                       str(order.pk), order.pk.hex, str(step.pk), order.customer, order.market, order.number,
                       str(order.due), order.currency, "24500", "24,500", "23891", "23,891",
                       "608.628755", "608.63", "2031-09-20", "PrivateNote", "PrivateVendor",
                       "PrivateBankRef", "PrivateResult", "PrivateOperator", flash, "<form", "<script"):
            with self.subTest(secret=secret):
                self.assertFalse(secret in body, "Private value or interactive content in display HTML")
