"""Owner-confirmed handoff of a saved visit to an existing private CRM profile."""
from concurrent.futures import ThreadPoolExecutor
from html import unescape
import re
from threading import Barrier

from django.contrib.auth.models import User
from django.db import close_old_connections, connections
from django.test import TransactionTestCase
from django.urls import reverse

from enterprise_portal.models import OwnerCustomerCommunication, OwnerCustomerProfile, TradeContact, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_contacts import followups
from workbench.models import Customer
from . import test_trade_fair_followup as fair
from .test_trade_handoff import day


class VisitFollowupTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fair.FairFollowupTests.setUpTestData.__func__)
    verified_client = fair.FairFollowupTests.verified_client
    step_url = fair.FairFollowupTests.step_url
    step = fair.FairFollowupTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.buyer = TradeContact.objects.create(owner=self.owner, kind="buyers", label="Buyer 51",
            status="已联系", specialty="ribbon", source="Fair booth A")
        entry = self.ops + f"?buyer={self.buyer.pk}"
        response = self.client.post(entry, dict(number="EX-51", customer=self.buyer.label, due=day(20),
                                                   currency="CNY", csrfmiddlewaretoken=self.csrf))
        self.assertEqual(response.status_code, 302)
        self.order = TradeOrder.objects.get(owner=self.owner)
        self.lead = dict(channel="展会", segment="批发商", source=self.buyer.source, stage="已联系",
                         next_date=day(2), action="Check colour")
        self.step("lead", **self.lead)
        self.step("design", item="A", name="First", request="test", spec="25mm",
                  color="red", qty=100, per_box=50, sample="S1")
        sample = self.step("sample", item="A", sample_id="S1", edition="新制", plate=0, film=0,
                           proof_fee=10, payer="自担")
        self.step("sample", action="parcel", swatches=[sample.pk], carrier="Local", tracking="FAIR-A",
                  sent=day(-4), wait_days=2, postage=8, outcome="待回访")
        self.url = self.step_url("lead")
        self.a = self.order.steps.get(kind="design")
        self.s = self.order.steps.get(kind="sample")
        self.b = self.step("design", item="B", name="Second", request="test", spec="27mm",
                           color="blue", qty=50, per_box=5, sample="S2")
        self.customer = Customer.objects.create(display_name="CRM-Atlas")
        self.profile = OwnerCustomerProfile.objects.create(owner=self.owner, customer=self.customer)
        self.peer = OwnerCustomerProfile.objects.create(owner=self.other_owner, customer=self.customer)
        self.detail = reverse("enterprise-workbench-customer-detail", args=[self.customer.pk])
        self.latest = self.step("lead", **dict(self.lead, channel="其他", source="Later meeting", stage="已寄样"))
        self.fields = dict(visit="save", revision=str(self.order.revision), csrfmiddlewaretoken=self.csrf,
                           visit_target=f"{self.profile.pk}:1", visit_styles=[str(self.a.pk)],
                           visit_samples=[str(self.s.pk)], happened_on=str(day()), next_follow_up_on=str(day(2)),
                           summary="Check <colour>", visit_confirm="yes")

    def post_visit(self, **changes):
        return self.client.post(self.url, dict(self.fields, **changes))

    def test_acquisition_identity_is_not_a_private_visit_profile(self):
        shared = Customer.objects.create(display_name="合成买方乙")
        self.step("lead", **dict(self.lead, buyer_record=shared.pk))
        page = self.client.get(self.url)
        self.assertIn(shared.pk, dict(page.context["form"].fields["buyer_record"].choices))
        self.assertNotContains(page, 'name="visit_target"')
        self.assertFalse(OwnerCustomerProfile.objects.filter(owner=self.owner, customer=shared).exists())
        self.assertContains(page, "按共享客户身份选择")
        self.assertContains(page, "获客统计关联不会自动建立个人档案")
        self.assertContains(page, reverse("enterprise-workbench-customers"))
        profile = OwnerCustomerProfile.objects.create(owner=self.owner, customer=shared)
        active = self.client.get(self.url)
        self.assertContains(active, f'value="{profile.pk}:{profile.revision}"')
        self.assertNotContains(active, "暂无可用于回访的个人档案")
        profile.archived = True
        profile.save()
        self.assertContains(self.client.get(self.url), "暂无可用于回访的个人档案")

    def test_saved_next_step_reaches_the_visible_crm_reminder_without_retyping(self):
        parcel = self.order.steps.get(kind="parcel")
        signed = self.step("sample", action="parcel", editing=parcel.pk, swatches=[self.s.pk],
                           carrier="Local", tracking="FAIR-A", sent=day(-4), signed=day(-1),
                           wait_days=3, postage=8, outcome="待回访")
        action = "Confirm <blue> & size"
        lead = self.step("lead", **dict(self.lead, stage="已寄样", buyer_record=self.customer.pk, action=action))
        html = self.client.get(self.url).content.decode()
        match = re.search(r'<form id="visit-form" method="post" action="([^"]+)">(.*?)</form>', html, re.S)
        self.assertIsNotNone(match)
        form = match[2]
        fields = dict(re.findall(r'<input type="(?:hidden|date)" name="([^"]+)" value="([^"]*)"', form))
        fields["summary"] = unescape(re.search(r'<textarea name="summary"[^>]*>(.*?)</textarea>', form, re.S)[1]).strip()
        self.assertEqual(fields["summary"], action, "The required visit note lost the latest saved next step")
        self.assertIn("已带入本单最近一次跟进的下一步", form)
        self.assertEqual(fields["next_follow_up_on"], str(day(2)))
        self.assertEqual(fields["happened_on"], str(day()))
        self.assertNotIn(" checked", form)
        self.assertFalse(self.profile.communications.exists())
        for name in ("visit_target", "visit_styles", "visit_samples", "visit_confirm"):
            fields[name] = self.fields[name]
        url = unescape(match[1]).split("#")[0]
        self.assertEqual(self.client.post(url, fields).status_code, 302)
        self.assertEqual(self.client.post(url, fields).status_code, 409)
        entry = self.profile.communications.get()
        for text in (f"业务跟进 #{lead.pk}", self.buyer.source, f"A（款式 #{self.a.pk}）",
                     "S1", f"FAIR-A（运单 #{signed.pk}）", action):
            self.assertIn(text, entry.summary)
        self.assertNotIn("Check colour", entry.summary)
        self.assertFalse(self.peer.communications.exists())
        agenda = self.ops + "?report=risks&agenda=1"
        target = self.detail + "?tab=overview#followups"
        self.assertContains(self.client.get(agenda), f'href="{target}">客户回访 · CRM-Atlas', count=1)
        self.assertContains(self.client.get(target), "Confirm &lt;blue&gt; &amp; size")
        self.assertNotContains(self.verified_client(self.other_owner)[0].get(agenda), target)
        self.profile.refresh_from_db()
        self.profile.details = {"outreach": "stop"}
        self.profile.save()
        self.assertNotContains(self.client.get(agenda), target)
        self.assertEqual(self.profile.communications.count(), 1)
        self.assertEqual(self.order.steps.filter(kind="parcel").count(), 2)

    def test_editable_visit_note_cannot_bypass_confirmation_or_revoked_owner_access(self):
        initial = self.client.get(self.url).context["visit_form"]
        self.assertEqual(initial["summary"].value(), self.lead["action"])
        empty = self.post_visit(summary="")
        self.assertEqual(empty.status_code, 400)
        self.assertIn("summary", empty.context["visit_form"].errors)
        edited = self.post_visit(summary="Check revised sample", visit_confirm="")
        self.assertEqual(edited.status_code, 400)
        self.assertEqual(edited.context["visit_form"]["summary"].value(), "Check revised sample")
        self.owner.groups.clear()
        self.assertEqual(self.post_visit(summary="Check revised sample").status_code, 403)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.revision, 1)

    def test_actual_form_to_crm_and_due_list_with_origin_style_and_sample(self):
        path = self.step_url("sample")
        self.assertContains(self.client.get(path), "tab=lead#visit-followup")
        page = self.client.get(self.url)
        html = page.content.decode()
        match = re.search(r'<form id="visit-form" method="post" action="([^"]+)">(.*?)</form>', html, re.S)
        self.assertIsNotNone(match)
        form = match[2]
        self.assertIn("CRM-Atlas", form)
        self.assertNotIn(f'value="{self.peer.pk}:1"', form)
        self.assertNotIn(" checked", form)
        self.assertNotIn(f'value="{self.profile.pk}:1" selected', form)
        self.assertIn("FAIR-A", form)
        self.assertRegex(form, r'<input [^>]*name="visit_confirm"[^>]*value="yes"')
        self.assertIn(f'value="{self.a.pk}"', form)
        self.assertIn(f'value="{self.s.pk}"', form)
        for field in self.fields:
            self.assertIn(f'name="{field}"', form)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        payload = {**self.fields, **dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form))}
        response = self.client.post(unescape(match[1]).split("#")[0], payload)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, self.detail + "?tab=overview#followups")
        row = OwnerCustomerCommunication.objects.get()
        self.assertEqual((row.profile_id, row.channel, row.happened_on, row.next_follow_up_on),
                         (self.profile.pk, "meeting", day(), day(2)))
        for expected in (self.order.number, self.buyer.source, "展会", "Later meeting", f"#{self.latest.pk}",
                         f"A（款式 #{self.a.pk}）", "S1", "FAIR-A", "Check <colour>"):
            self.assertIn(expected, row.summary)
        self.assertNotIn(f"款式 #{self.b.pk}", row.summary)
        self.assertContains(self.client.get(response.url), "Check &lt;colour&gt;")
        self.assertEqual(list(followups(self.owner, day(2))[1]), [self.profile])
        self.assertFalse(followups(self.owner, day(1))[1].exists())
        other, _ = self.verified_client(self.other_owner)
        self.assertNotContains(other.get(self.detail), "FAIR-A")
        self.assertEqual(self.post_visit().status_code, 409)
        self.assertEqual(self.post_visit(visit_target=f"{self.profile.pk}:2").status_code, 409)
        self.assertNotContains(self.client.get(self.url), 'id="visit-form"')
        self.assertEqual(OwnerCustomerCommunication.objects.count(), 1)
        self.order.refresh_from_db()
        self.assertEqual(str(self.order.revision), self.fields["revision"])
        self.assertEqual(self.order.steps.filter(kind="parcel").count(), 1)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.revision, 2)
        self.profile.details = {"outreach": "stop"}
        self.profile.save()
        self.assertFalse(followups(self.owner, day(2))[1].exists())

    def test_two_styles_without_a_sample_and_no_name_or_attribution_guess(self):
        same = OwnerCustomerProfile.objects.create(owner=self.owner, customer=Customer.objects.create(
            display_name=self.buyer.label))
        result = self.post_visit(visit_styles=[str(self.a.pk), str(self.b.pk)], visit_samples=[])
        self.assertEqual(result.status_code, 302)
        row = OwnerCustomerCommunication.objects.get()
        self.assertEqual(row.profile, self.profile)
        self.assertIn(f"B（款式 #{self.b.pk}）", row.summary)
        self.assertNotIn("FAIR-A", row.summary)
        self.assertFalse(same.communications.exists())
        self.assertFalse(self.order.steps.filter(kind="lead", details__buyer_record=self.customer.pk).exists())

    def test_previous_explicit_link_constrains_choices_and_merged_stop_is_not_bypassed(self):
        other = OwnerCustomerProfile.objects.create(owner=self.owner, customer=Customer.objects.create(
            display_name="Distinct"))
        self.step("lead", **dict(self.lead, buyer_record=self.customer.pk))
        self.step("lead", **self.lead)
        page = self.client.get(self.url)
        options = dict(page.context["visit_form"].fields["visit_target"].choices)
        self.assertEqual(set(options), {"", self.fields["visit_target"]})
        self.assertEqual(self.post_visit(revision=self.order.revision, visit_target=f"{other.pk}:1").status_code, 400)
        parent = Customer.objects.create(display_name="Opted out", merged_into=self.customer)
        OwnerCustomerProfile.objects.create(customer=parent, owner=self.owner, details={"outreach": "stop"})
        self.assertNotContains(self.client.get(self.url), 'id="visit-form"')
        self.assertEqual(self.post_visit(revision=self.order.revision).status_code, 400)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())

    def test_incomplete_legacy_lead_cannot_be_given_a_fabricated_source(self):
        TradeStep.objects.create(order=self.order, actor=self.owner, kind="lead", details={"stage": "已联系"})
        page = self.client.get(self.url)
        self.assertContains(page, "来源资料不完整")
        self.assertNotContains(page, 'id="visit-form"')
        self.assertEqual(self.post_visit().status_code, 409)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())

    def test_older_visit_cannot_replace_a_newer_diary_entry_or_hide_its_due_day(self):
        self.profile.communications.create(happened_on=day(), channel="phone", summary="Existing",
                                           next_follow_up_on=day(3))
        self.assertEqual(self.post_visit(happened_on=day(-1)).status_code, 400)
        self.assertEqual(OwnerCustomerCommunication.objects.get().summary, "Existing")
        self.assertFalse(followups(self.owner, day(2))[1].exists())

    def test_explicit_confirmation_dates_and_current_selections_required(self):
        for bad in (dict(visit_confirm=""), dict(visit_target=""), dict(next_follow_up_on=""),
                    dict(next_follow_up_on=str(day(-1))), dict(happened_on=str(day(1))),
                    dict(visit_styles=[]), dict(visit_styles=[self.s.pk]), dict(visit_styles=[self.b.pk]),
                    dict(visit_styles=[self.a.pk, self.a.pk]), dict(visit_samples=[self.b.pk]),
                    dict(visit_target=[self.fields["visit_target"]]*2), dict(source="invented")):
            with self.subTest(bad=bad):
                self.assertEqual(self.post_visit(**bad).status_code, 400)
        self.assertEqual(self.post_visit(csrfmiddlewaretoken="").status_code, 403)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())

    def test_stale_order_and_paused_or_refused_lead_fail_closed(self):
        self.step("design", item="A", name="Revised", request="new", spec="23mm",
                  color="blue", qty=50, per_box=5, sample="S3")
        self.assertEqual(self.post_visit().status_code, 409)
        self.assertEqual(self.post_visit(revision=self.order.revision).status_code, 400)
        for stage in ("暂停", "拒绝联系"):
            self.step("lead", **dict(self.lead, stage=stage))
            self.assertNotContains(self.client.get(self.url), 'id="visit-form"')
            self.assertEqual(self.post_visit(revision=self.order.revision).status_code, 409)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())

    def test_other_owner_card_refusal_and_existing_crm_stop_are_respected(self):
        peer, token = self.verified_client(self.other_owner)
        self.assertEqual(peer.post(self.url, dict(self.fields, csrfmiddlewaretoken=token)).status_code, 404)
        self.assertEqual(self.post_visit(visit_target=f"{self.peer.pk}:1").status_code, 400)
        for state in (dict(archived=True), dict(status="blacklist"), dict(details={"outreach": "stop"})):
            OwnerCustomerProfile.objects.filter(pk=self.profile.pk).update(**state)
            self.assertEqual(self.post_visit().status_code, 400)
            OwnerCustomerProfile.objects.filter(pk=self.profile.pk).update(
                archived=False, status="active", details={})
        TradeContact.objects.filter(pk=self.buyer.pk).update(status="拒绝联系")
        self.assertEqual(self.post_visit().status_code, 409)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())

    def test_contact_interval_profile_revision_and_merged_identity_require_new_review(self):
        self.profile.details = {"contact_gap": 5}
        self.profile.save()
        page = self.post_visit()
        self.assertContains(page, "最早可在", status_code=400)
        self.assertContains(page, "Check &lt;colour&gt;", status_code=400)
        self.profile.revision += 1
        self.profile.save()
        self.assertEqual(self.post_visit(next_follow_up_on=day(6)).status_code, 400)
        self.customer.merged_into = Customer.objects.create(display_name="New identity")
        self.customer.save()
        self.assertEqual(self.post_visit(visit_target=f"{self.profile.pk}:2", next_follow_up_on=day(6)).status_code, 400)
        self.assertFalse(OwnerCustomerCommunication.objects.exists())


class ConcurrentVisitTests(TransactionTestCase):
    def test_concurrent_saves_for_different_profiles_cannot_record_one_visit_twice(self):
        owner = User.objects.create_superuser("synthetic-visit")
        order = TradeOrder.objects.create(owner=owner, number="V1", customer="Unresolved", due=day(9),
                                          currency="CNY", revision=2)
        TradeStep.objects.create(order=order, actor=owner, kind="lead", details={
            "stage": "已联系", "channel": "展会", "source": "Stand A", "next_date": str(day(1))})
        design = TradeStep.objects.create(order=order, actor=owner, kind="design", details={
            "item": "V", "name": "Synthetic", "spec": "15mm", "color": "red", "qty": 5, "per_box": 1})
        address = reverse("enterprise-trade-operations") + f"?order={order.pk}&tab=lead"
        clients = []
        for name in ("Desk", "Booth"):
            profile = OwnerCustomerProfile.objects.create(owner=owner, customer=Customer.objects.create(display_name=name))
            client = EmailVerifiedClient(enforce_csrf_checks=True)
            client.force_login(owner)
            token = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', client.get(address).content)[1].decode()
            clients.append((client, dict(visit="save", revision="2", csrfmiddlewaretoken=token,
                visit_target=f"{profile.pk}:1", visit_styles=[str(design.pk)], happened_on=str(day()),
                next_follow_up_on=str(day(1)), summary="Next meeting", visit_confirm="yes")))
        barrier = Barrier(2)

        def submit(pair):
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                return pair[0].post(address, pair[1]).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(submit, clients)), [302, 409])
        self.assertEqual(OwnerCustomerCommunication.objects.count(), 1)
