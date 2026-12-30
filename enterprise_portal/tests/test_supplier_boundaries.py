"""Synthetic directory status, dated reply provenance and trial controls."""
from datetime import date, timedelta
from unittest.mock import patch

from django.urls import reverse

from enterprise_portal.models import BusinessQuoteDraft, SupplyItem, TradeContact
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_trade_handoff as flow, test_trade_supply_choices as choices


class SupplierBoundaryTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    post = staticmethod(flow.TradeHandoffTests.post)
    create_sourcing = flow.TradeHandoffTests.create_sourcing
    reply_fields = flow.TradeHandoffTests.reply_fields
    add_reply = flow.TradeHandoffTests.add_reply
    quote_fields = flow.TradeHandoffTests.quote_fields
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url
    register = choices.SupplyChoiceTests.register
    search = choices.SupplyChoiceTests.search
    material = "AA 12mm"
    first = date(2032, 2, 28)

    def setUp(self):
        super().setUp()
        clock = patch("django.utils.timezone.localdate", return_value=self.first)
        self.clock = clock.start()
        self.addCleanup(clock.stop)
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.pricing = flow.TradeHandoffTests.pricing_case(self)
        self.directory = self.ops + "?directory=suppliers"
        self.url = self.directory + f"&order={self.order.pk}"
        self.revision = self.order.revision

    def unchanged(self):
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, self.revision)
        self.assertFalse(self.order.steps.filter(kind__in=("offer", "cost", "contract", "material")).exists())

    def suspend(self, card):
        values = dict(label=card.label, specialty=card.specialty, source=card.source,
                      status="暂停合作", version=card.version, csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.url + f"&edit={card.pk}", values).status_code, 302)
        card.refresh_from_db()
        self.assertEqual((card.status, card.version), ("暂停合作", 2))

    def test_material_available_before_suspended_pages(self):
        backup = self.register("备选甲", "", self.material)
        # Fill exactly one page with more recent inactive matches.
        cards = [TradeContact(owner=self.owner, kind="suppliers", label=f"归档{i}",
                              status="暂停合作", specialty="模拟", source="模拟") for i in range(24)]
        TradeContact.objects.bulk_create(cards)
        SupplyItem.objects.bulk_create([SupplyItem(contact=c, material=self.material, primary=True) for c in cards])
        TradeContact.objects.filter(pk=backup.pk).update(updated=backup.updated - timedelta(days=1))
        first = self.search(self.material)
        second = self.client.get(self.ops, dict(directory="suppliers", material=self.material,
                                               order=self.order.pk, page=2))
        rows = list(first.context["page"]) + list(second.context["page"])
        self.assertEqual({r.pk for r in rows}, {backup.pk, *(c.pk for c in cards)})
        self.assertEqual(len(rows), 25)
        self.assertContains(first, "暂无可用主供")
        self.assertEqual(self.client.get(self.url).context["page"][0].status, "暂停合作")
        self.unchanged()
        self.observed = dict(backup_position=rows.index(backup)+1, available_links=first.content.count(b"vendor="))
        self.assertEqual(rows[0].label, backup.label, "backup hidden")
        self.assertContains(first, f"vendor={backup.pk}", count=1)
        self.assertNotContains(second, "带回比价")
        self.assertContains(first, "资质有效期")
        self.assertContains(first, "量产")

    def test_material_note_matches_filtered_cards(self):
        self.register("主供甲", self.material, "")
        self.register("备选乙", "", self.material)
        paused = self.register("归档丙", self.material, "", "暂停合作")
        self.assertContains(self.search(self.material), "已有主供和备供")
        notes = []
        for label in ("主供甲", "备选乙", paused.label, "无此匹配"):
            page = self.client.get(self.ops, dict(directory="suppliers", material=self.material, q=label))
            self.assertEqual([c.label for c in page.context["page"]], [] if label == "无此匹配" else [label])
            notes.append(page.context["supply_note"].split("，")[0].split("。")[0])
        self.unchanged()
        self.observed = dict(notes=notes)
        self.assertEqual(notes, ["暂无可用备供", "暂无可用主供", "没有可比价的主供或备供", "没有可比价的主供或备供"],
                         "wrong filtered status")

    def test_suspension_blocks_stale_links_with_visible_reason(self):
        primary = self.register("旧主供", self.material, "")
        backup = self.register("其他厂", "", self.material)
        offer = self.step_url("offer") + "&vendor="
        before = self.client.get(offer + str(primary.pk))
        self.assertEqual(before.context["form"]["vendor"].value(), primary.label)
        self.clock.return_value = self.first + timedelta(days=1)
        self.suspend(primary)
        page = self.search(self.material)
        self.assertContains(page, "暂停合作")
        self.assertNotContains(page, f"vendor={primary.pk}")
        self.assertContains(page, f"vendor={backup.pk}")
        self.assertContains(self.client.get(self.url + f"&edit={primary.pk}"), primary.label)
        self.assertEqual(self.client.get(self.url + f"&quality_history={primary.pk}").status_code, 200)
        listing = self.client.get(self.ops + f"?vendor={primary.pk}")
        direct = self.client.get(offer + str(primary.pk))
        self.assertFalse(listing.context.get("selection"))
        self.assertFalse(direct.context["form"]["vendor"].value())
        self.assertNotIn(primary, list(direct.context["suggestions"]))
        self.assertEqual(self.client.get(offer + str(backup.pk)).context["form"]["vendor"].value(), backup.label)
        self.unchanged()
        reason = "这条资料当前不可选，供应商已暂停合作"
        self.observed = dict(order_reason=reason in direct.content.decode(), list_reason=reason in listing.content.decode(),
                             list_warning_visible="这条资料当前不可选" in listing.content.decode())
        self.assertTrue(self.observed["order_reason"] and self.observed["list_reason"], "missing suspension reason")

    def test_directory_selector_cannot_relabel_explicit_reply(self):
        other = self.register("目录乙", "", self.material)
        request, _ = self.create_sourcing(self.client, self.csrf)
        reply = self.add_reply(self.client, self.csrf, request, supplier="原回复甲", reference="A-1")
        url = self.step_url("offer") + f"&reply={reply.pk}"
        first = self.client.get(url)
        self.assertTrue(first.context["seeded"])
        self.assertEqual(first.context["form"]["vendor"].value(), "原回复甲")
        mixed = self.client.get(url + f"&vendor={other.pk}")
        form = mixed.context["form"]
        self.assertEqual(form["price"].value(), reply.terms["unit_price"])
        self.assertIn("A-1", form["reference"].value())
        forged = dict(revision=self.revision, csrfmiddlewaretoken=self.csrf, item="A", vendor=other.label,
                      position="备选", reference=form["reference"].value(), price="2", unit="码", tax="含税含运",
                      moq=100, need=200, lead=7, quality="稳定", priority="价格")
        refused = self.client.post(url + f"&vendor={other.pk}", forged)
        self.assertContains(refused, "带入的供应商、凭据、起订量、交期或价格有变")
        self.unchanged()
        self.observed = dict(shown=form["vendor"].value(), original=reply.terms["supplier"],
                             price=str(form["price"].value()), warning=bool(mixed.context.get("warning")))
        self.assertEqual(form["vendor"].value(), reply.terms["supplier"], "mislabelled source")
        self.assertContains(mixed, "未带入名录")
        self.suspend(other)
        suspended = self.client.get(url + f"&vendor={other.pk}")
        self.assertContains(suspended, "供应商已暂停合作")
        self.assertEqual(suspended.context["form"]["vendor"].value(), "原回复甲")
        self.clock.return_value = self.first + timedelta(days=15)
        expired = self.client.get(url + f"&vendor={other.pk}")
        self.assertFalse(expired.context.get("seeded"))
        self.assertFalse(expired.context["form"]["vendor"].value())
        self.assertContains(expired, "只可带入有效的人民币报价")
        self.unchanged()

    def test_expiry_is_inclusive_history_and_private_draft_survive(self):
        primary = self.register("原厂", self.material, "")
        sourcing, url = self.create_sourcing(self.client, self.csrf)
        reply = self.add_reply(self.client, self.csrf, sourcing, supplier=primary.label, reference="RFQ-A",
                               valid_until="2032-02-29", lead_time="1 天")
        backup = self.add_reply(self.client, self.csrf, sourcing, supplier="另厂", reference="RFQ-B",
                                unit_price="3", lead_time="1 天")
        self.clock.return_value = date(2032, 2, 29)
        self.assertContains(self.client.get(url), f'option value="{reply.pk}"')
        fields = self.quote_fields(self.csrf, sourcing, reply, valid_days=0)
        created = self.post(self.client, url, fields)
        self.assertEqual(created.status_code, 302)
        draft = BusinessQuoteDraft.objects.get(owner=self.owner)
        revision = draft.revisions.get(revision=1)
        original = revision.snapshot
        self.assertEqual(original["supplier_basis"]["tiers"][0]["terms"], reply.terms)
        self.suspend(primary)
        # The stored reply carries a name, not a foreign key to the mutable card.
        self.assertContains(self.client.get(url), f'option value="{reply.pk}"')
        self.clock.return_value = date(2032, 3, 1)
        page = self.client.get(url)
        self.assertContains(page, "供应商回复已过期")
        self.assertNotContains(page, f'option value="{reply.pk}"')
        self.assertContains(page, f'option value="{backup.pk}"')
        refused = self.post(self.client, url, self.quote_fields(self.csrf, sourcing, reply))
        self.assertContains(refused, "已过期", status_code=409)
        readback = self.client.get(url + "?history=1")
        group, = readback.context["groups"]
        self.assertEqual([r["reply_id"] for r in group["offered"]], [backup.pk])
        old, = group["others"]
        self.assertEqual((old["source"], old["reply_id"], old["terms"]), (sourcing.pk, reply.pk, reply.terms))
        self.assertContains(readback, "RFQ-A · 查看原询价")
        self.assertContains(readback, "供应商回复已过期")
        archived = self.client.get(created["Location"])
        self.assertContains(archived, "报价已过期")
        self.assertContains(archived, "供应商成本来源（不可变快照）")
        self.assertContains(archived, "原厂 / RFQ-A")
        self.assertContains(archived, "有效至 2032-02-29")
        self.assertNotContains(archived, "RFQ-B")
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(created["Location"]).status_code, 404)
        clerk = EmailVerifiedClient()
        clerk.force_login(self.registrar)
        self.assertEqual(clerk.get(created["Location"]).status_code, 403)
        later, new_url = self.create_sourcing(self.client, self.csrf)
        later_page = self.client.get(new_url + "?history=1")
        group, = later_page.context["groups"]
        self.assertFalse(group["offered"])
        self.assertEqual({r["reply_id"] for r in group["others"]}, {reply.pk, backup.pk})
        self.assertContains(later_page, f'href="{url}"')
        self.assertNotEqual(later.pk, sourcing.pk)
        seed = self.client.get(self.step_url("offer") + f"&reply={reply.pk}")
        self.assertFalse(seed.context.get("seeded"))
        self.assertFalse(seed.context["form"]["vendor"].value())
        revision.refresh_from_db()
        self.assertEqual(revision.snapshot, original)
        self.assertEqual((BusinessQuoteDraft.objects.count(), draft.revisions.count()), (1, 1))
        self.unchanged()
        self.observed = dict(valid_through="2032-02-29", day_after=refused.status_code, history=old["terms"]["reference"],
                             selectable=["RFQ-B"], frozen_price=original["calculation"]["tiers"][0]["unit_price"],
                             same_label_binding=False, revisions=draft.revisions.count(),
                             expired_draft_owner=archived.status_code, peer=404, registrar=403, later_offers=0)

    def test_registration_and_notes_are_not_qualification_decisions(self):
        # A dated follow-up and free-text remarks are not structured qualification evidence.
        fields = dict(label="模拟主厂", specialty="试样", source="模拟",
                      status="合作中", main_items=self.material, registration="SYNTHETIC-001",
                      next_day="2032-02-29", notes="模拟资质到期 2032-02-29，仅试单", csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(self.url, fields).status_code, 302)
        primary = TradeContact.objects.get(label=fields["label"], owner=self.owner)
        backup = self.register("模拟备厂", "", self.material)
        for day in (self.first, date(2032, 2, 29), date(2032, 3, 1)):
            self.clock.return_value = day
            page = self.search(self.material)
            self.assertContains(page, f"vendor={primary.pk}")
            self.assertContains(page, f"vendor={backup.pk}")
            self.assertNotContains(page, "资质已核实")
            detail = self.client.get(self.url + f"&edit={primary.pk}")
            self.assertEqual(detail.context["form"]["notes"].value(), fields["notes"])
            self.assertEqual(detail.context["supply"]["registration"].value(), fields["registration"])
        primary.refresh_from_db()
        self.assertEqual((primary.version, primary.status, primary.next_day), (1, "合作中", date(2032, 2, 29)))
        self.unchanged()
        self.observed = dict(dates=3, manual_status=primary.status, both_links=True,
                             text_expiry_automated=False, automatic_order=False)

    def test_card_and_history_role_boundaries(self):
        card = self.register("仅限甲", self.material, "")
        sourcing, url = self.create_sourcing(self.client, self.csrf)
        self.add_reply(self.client, self.csrf, sourcing, reference="OWNER-ONLY")
        self.suspend(card)
        other, _ = self.verified_client(self.other_owner)
        clerk = EmailVerifiedClient()
        clerk.force_login(self.registrar)
        own = self.client.get(url + "?history=1")
        self.assertContains(own, "OWNER-ONLY")
        for target in (self.directory + f"&edit={card.pk}", self.ops + f"?vendor={card.pk}",
                       self.url + f"&quality_history={card.pk}", url, url + "?history=1"):
            for client, code in ((other, 404), (clerk, 403)):
                response = client.get(target)
                self.assertEqual(response.status_code, code, target)
                self.assertNotIn("仅限甲", response.content.decode())
                self.assertNotIn("OWNER-ONLY", response.content.decode())
        self.unchanged()
        self.observed = dict(owner=own.status_code, peer=404, registrar=403, paths=5)

    def test_passed_trial_and_price_cannot_approve_volume(self):
        self.step("design", item="A", name="提花带", request="模拟", spec="定位印", color="红", qty=100,
                  per_box=50, sample="样", critical_process="双面定位印")
        sample = self.step("design", action="trial", item="A", route="试做", unit="米", input_qty=4,
                           leftover=0, net=2, allowance=10, tested=2, passed=2, downstream="通过", evidence="T-2")
        self.assertIn("仍需确认封样和量产能力", sample.details["result"])
        quote = dict(item="A", vendor="试做厂", position="备选", reference="T-2", price=2, unit="码",
                     tax="含税含运", moq=100, need=200, lead=2, quality="稳定", priority="价格")
        price = self.step("offer", **quote)
        status = self.step("offer", **quote, sample_status="passed", delivery_status="possible")
        for offer in (price, status):
            self.assertIn("实际承接工厂及试做凭据", offer.details["result"])
        choices = dict(self.client.get(self.step_url("cost")).context["form"].fields["offer"].choices)
        self.assertFalse({str(price.pk), str(status.pk)}.intersection(choices))
        self.assertContains(self.client.get(self.step_url("design")), "待核对特殊工艺承接能力和价格")
        signed = dict(contract="C", amount=100, deposit=0, balance_date=flow.day(5), terms="模拟")
        self.step("contract", "签约前请先", **signed)
        documented = self.step("offer", **quote, sample_status="passed", delivery_status="possible",
                               capability="试做厂 T-2 工艺凭据")
        self.step("contract", "签约前请先", **signed)
        cost = self.step("cost", source="供应商实报", offer=documented.pk, **self.pricing)
        self.assertEqual(str(cost.details["offer"]), str(documented.pk))
        self.assertFalse(self.order.steps.filter(kind__in=("contract", "material", "plan", "proof")).exists())
        self.observed = dict(trial_passed=2, design_qty=100, unverified_offers_excluded=2,
                             manual_cost=True, contract=False, production=False)
