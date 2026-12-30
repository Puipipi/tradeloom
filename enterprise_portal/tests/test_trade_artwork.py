"""Synthetic repeat orders, customer-specific proof and permission references only."""
from unittest.mock import patch

from django.contrib.auth.models import User
from django.urls import reverse

from enterprise_portal.models import OwnerCustomerProfile, TradeAssignment, TradeOrder
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import Customer
from . import test_trade_handoff as flow


class PrintReferenceTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.buyer = Customer.objects.create(display_name="Shared label")
        self.other = Customer.objects.create(display_name=self.buyer.display_name)
        self.profile = OwnerCustomerProfile.objects.create(owner=self.owner, customer=self.buyer)
        self.unrelated = OwnerCustomerProfile.objects.create(owner=self.owner, customer=self.other)
        self.old = self.new_order("ORIGINAL", self.buyer)
        self.design = self.step("design", **self.design_data())
        self.proof = self.seal("1")
        self.new = self.new_order("REPEAT", self.buyer)

    def new_order(self, number, buyer=None, market="Local"):
        self.order = TradeOrder.objects.create(owner=self.owner, number=number, customer="Shared label",
            market=market, currency="CNY", due=flow.day(5))
        if buyer:
            self.bind(buyer.pk)
        return self.order

    def bind(self, pk):
        self.step("lead", channel="展会", segment="批发商", source="Local", stage="已联系",
                  next_date=flow.day(1), action="Review", buyer_record=pk)

    def design_data(self):
        return dict(item="A", name="Ribbon", request="PrivateRequest", spec="PrivateSpec", color="blue",
                    qty=40, per_box=20, sample="PrivateSample", file="PrivateFile",
                    print_note="PrivatePrint", paper="PrivatePaper")

    def seal(self, version, decision="确认封样"):
        return self.step("sample", action="proof", item="A", version=version, decision=decision,
                         location="PrivateLocation", evidence="PrivateEvidence", checkpoint="PrivateCheckpoint")

    def url(self, order):
        return f"{self.ops}?order={order.pk}&tab=design"

    def post(self, order, action="print_lookup", **changes):
        self.profile.refresh_from_db()
        fields = dict(csrfmiddlewaretoken=self.csrf, revision=order.revision, action=action,
                      print_scope=f"{self.profile.pk}:{self.profile.revision}", confirm="on")
        if action == "print_register":
            fields.update(seal=str(self.proof.pk), artwork_code="ART-01", print_code="PLATE-01",
                          permission_code="APPROVAL-01", valid_until=flow.day(15))
        else:
            fields.update(ref_sku="A")
        return self.client.post(self.url(order), dict(fields, **changes))

    def register(self, **changes):
        self.assertEqual(self.post(self.old, "print_register", **changes).status_code, 302)

    def test_copy_does_not_restore_the_previous_buyer_or_its_sample_terms(self):
        self.order = self.old
        row = self.step("sample", item="A", sample_id="FIRST-BUYER", edition="新制",
                        plate="12", film="1", proof_fee="4", payer="客户", minimum=10)
        lead = self.order.steps.filter(kind="lead").first()
        sample_url = self.step_url("sample")
        lead_url = self.step_url("lead")
        before = self.client.get(f"{sample_url}&copy={row.pk}")
        self.assertEqual(before.context["form"]["sample_id"].value(), "FIRST-BUYER")
        repeat = self.client.get(f"{lead_url}&copy={lead.pk}")
        self.assertFalse(repeat.context["form"]["buyer_record"].value())
        self.assertEqual(repeat.context["form"]["source"].value(), "Local")
        # Changing back later must not make a stale link live again.
        for target in (self.other.pk, self.buyer.pk, "unlink"):
            self.bind(target)
            for base, pk, key in [(sample_url, row.pk, "sample_id"), (lead_url, lead.pk, "source")]:
                with self.subTest(target=target, tab=key):
                    page = self.client.get(f"{base}&copy={pk}")
                    self.assertContains(page, "未带入旧记录")
                    self.assertNotContains(page, f'&copy={pk}"')
                    self.assertFalse(page.context["form"][key].value())

    def test_design_duplicate_and_workbook_seed_leave_the_barcode_check_to_the_user(self):
        self.order = self.new
        data = dict(self.design_data(), carton_code="厂-A", other_barcodes="on")
        design = self.step("design", **data)
        self.bind(self.buyer.pk)
        url = self.step_url("design")
        page = self.client.get(f"{url}&copy={design.pk}")
        preview = self.client.post(url, dict(data, action="prefill", revision=self.order.revision,
                                            csrfmiddlewaretoken=self.csrf))
        for response in (page, preview):
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.context["form"]["other_barcodes"].value())
            self.assertEqual(response.context["form"]["carton_code"].value(), "厂-A")
        design.refresh_from_db()
        self.assertTrue(design.details["other_barcodes"])

    def test_artwork_success_is_for_one_redirect_and_preserves_the_anchor(self):
        response = self.post(self.old, "print_register")
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.endswith("#artwork"))
        self.assertContains(self.client.get(response.url), "档案已更新，请按款号核对。", count=1)
        self.assertNotContains(self.client.get(response.url), "档案已更新，请按款号核对。")

    def test_lookup_reloads_same_order_after_rescheduling_and_blocks_stale_revision(self):
        self.register()
        self.assertContains(self.post(self.new), "ART-01")
        old_revision = self.new.revision
        TradeOrder.objects.filter(pk=self.new.pk).update(due=flow.day(16))
        self.assertNotIn(b"ART-01", self.post(self.new).content)
        TradeOrder.objects.filter(pk=self.new.pk).update(due=flow.day(15), revision=old_revision + 1)
        self.assertEqual(self.post(self.new).status_code, 409)
        self.new.refresh_from_db()
        self.assertContains(self.post(self.new), "ART-01")

    def test_new_supplier_offer_stales_open_lookup_and_preserves_reference_only(self):
        self.register()
        self.step("design", **self.design_data())
        fields = dict(item="A", position="备选", unit="件", price=2, tax="含税含运", moq=1,
                      need=40, lead=2, quality="稳定", priority="品质")
        self.step("offer", vendor="First supplier", reference="Q1", **fields)
        revision = self.new.revision
        self.step("offer", vendor="Next supplier", reference="Q2", **fields)
        self.assertEqual(self.post(self.new, revision=revision).status_code, 409)
        result = self.post(self.new)
        self.assertContains(result, "ART-01")
        self.assertNotIn("vendor", result.context["print_result"])
        self.assertNotIn("print_code", self.new.steps.last().details)

    def test_source_rejection_after_lookup_blocks_reuse_and_earlier_form(self):
        self.register()
        self.assertContains(self.post(self.new), "ART-01")
        self.order = self.old
        before = self.old.revision
        self.step("sample", action="proof", item="A", version="2", decision="退回整改",
                  defect="Wrong ink", checkpoint="Correct ink", evidence="Revision request")
        self.assertNotIn(b"ART-01", self.post(self.new).content)
        self.assertEqual(self.post(self.old, "print_register", revision=before).status_code, 409)

    def test_same_customer_independent_sku_cannot_borrow_seal_or_permission(self):
        self.register()
        self.step("design", **dict(self.design_data(), item="B"))
        self.step("sample", action="proof", item="B", version="1", decision="确认封样",
                  location="Independent", checkpoint="Independent", evidence="Confirmed B")
        self.assertNotIn(b"ART-01", self.post(self.new, ref_sku="B").content)
        self.assertNotEqual(self.post(self.new, "print_register", seal=self.proof.pk).status_code, 302)
        self.assertNotIn(b"ART-01", self.post(self.new, ref_sku="B").content)
        self.assertNotIn("print_code", self.new.steps.last().details)

    def test_merge_into_existing_customer_never_transfers_prior_authority(self):
        self.register()
        before = self.profile.pk
        other = self.new_order("CANONICAL", self.other)
        self.buyer.merged_into = self.other
        self.buyer.save()
        self.profile = self.unrelated
        self.assertEqual(self.post(other, print_scope=f"{before}:2").status_code, 409)
        self.assertNotIn(b"ART-01", self.post(other).content)
        self.assertNotIn("print_references", self.profile.details)
        self.order = self.new
        self.bind(self.other.pk)
        self.assertNotIn(b"ART-01", self.post(self.new).content)

    def test_rebound_repeat_requires_current_customer_design_before_showing_seal(self):
        self.register()
        self.bind(self.other.pk)  # Same display name, independent customer.
        self.step("design", **self.design_data())
        self.seal("1")
        self.bind(self.buyer.pk)
        for version in (None, "2"):
            if version:
                self.seal(version)  # Re-sealing the other buyer's design is insufficient.
            with self.subTest(reseal=version):
                page = self.post(self.new)
                self.assertContains(page, "ART-01")
                self.assertNotContains(page, "本单产前样 · 确认封样")
                self.assertContains(page, "款式早于本次客户关联")
                self.assertNotContains(page, 'value="print_register"')
        self.step("design", **dict(self.design_data(), print_note="Current customer artwork"))
        self.assertContains(self.post(self.new), "本单产前样 · 当前款式尚未确认")
        self.seal("3")
        self.assertContains(self.post(self.new), "本单产前样 · 确认封样")

    def test_review_distinguishes_print_lookup_from_image_release(self):
        from enterprise_portal.models import PurchaseReturn

        self.register()
        for order in (self.old, self.new):
            PurchaseReturn.objects.create(order=order, vendor="Same supplier", purchase="PO-" + order.number,
                contact="Internal", sent=flow.day(0), secret_from=flow.day(0), terms="Private terms")
        check = f'{reverse("enterprise-deadlines")}?order={self.new.pk}'
        page = self.post(self.new)
        self.assertContains(page, "ART-01")
        self.assertContains(page, "图片外发授权")
        self.assertContains(page, f'href="{check}">核对本单供应商的保密约定</a>')
        for text in ("Private terms", "Same supplier", "APPROVAL-01"):
            self.assertNotContains(page, text)
        contracts = self.client.get(check)
        self.assertContains(contracts, "PO-REPEAT")
        self.assertNotContains(contracts, "PO-ORIGINAL")
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(check).status_code, 404)
        self.assertEqual(self.post(self.new, "print_withdraw").status_code, 302)
        withdrawn = self.post(self.new)
        self.assertNotContains(withdrawn, "ART-01")
        self.assertContains(withdrawn, "图片外发授权")

    def test_newer_rejected_repeat_proof_and_earlier_lookup_are_distinguished(self):
        self.register()
        self.step("design", **dict(self.design_data(), print_note="Different artwork"))
        self.step("sample", action="proof", item="A", version="2", decision="退回整改",
                  defect="Wrong ink", checkpoint="Correct ink", evidence="Revision request")
        page = self.post(self.new)
        self.assertContains(page, "ART-01")
        self.assertTrue("本单产前样 · 退回整改" in page.content.decode(),
                        "The registered artwork appears without the repeat order's rejection")
        self.assertNotContains(page, "核对当前版本")
        self.assertNotContains(page, "Wrong ink")
        self.step("design", **dict(self.design_data(), print_note="Corrected artwork"))
        revised = self.post(self.new)
        self.assertContains(revised, "本单产前样 · 当前款式尚未确认")
        self.assertNotContains(revised, "本单产前样 · 退回整改")
        self.step("sample", action="proof", item="A", version="3", decision="确认封样",
                  evidence="Replacement accepted", location="New seal", checkpoint="Correct ink",
                  correction="Corrected artwork rechecked")
        self.assertContains(self.post(self.new), "本单产前样 · 确认封样")

    def test_sealed_source_and_reviewed_lookup_return_only_references_without_order_writes(self):
        page = self.client.get(self.url(self.old))
        self.assertContains(page, 'value="print_register"')
        self.assertContains(page, f'value="{self.proof.pk}"')
        original = (self.old.revision, self.new.revision)
        self.register()
        page = self.client.get(self.url(self.new))
        self.assertContains(page, 'value="print_lookup"')
        self.assertNotContains(page, "ART-01")
        self.assertNotContains(page, "PrivatePrint")
        result = self.post(self.new)
        for code in ("ART-01", "PLATE-01", str(flow.day(15)), f"封样记录 #{self.proof.pk}"):
            self.assertContains(result, code)
        for value in ("Private", "APPROVAL-01", self.buyer.pk, "data-printing="):
            self.assertNotContains(result, value)
        self.assertFalse(result.context["form"].is_bound)
        self.old.refresh_from_db()
        self.new.refresh_from_db()
        self.assertEqual((self.old.revision, self.new.revision), original)
        self.assertEqual(list(self.new.steps.values_list("kind", flat=True)), ["lead"])

    def test_same_label_with_conflicting_or_missing_link_never_inherits_printing(self):
        self.assertContains(self.client.get(self.url(self.new)), "PrivatePrint")
        for order in (self.new_order("OTHER", self.other), self.new_order("NO-LINK")):
            page = self.client.get(self.url(order))
            self.assertNotContains(page, "PrivatePrint")
            self.assertNotContains(page, "PrivatePaper")
        self.register()
        for order in (self.new_order("THIRD", self.other), self.new_order("UNLINKED"),
                      self.new_order("MARKET", self.buyer, "Other")):
            self.assertNotIn(b"ART-01", self.post(order).content)

    def test_relinked_order_cannot_register_a_different_customers_design_by_resealing(self):
        self.order = self.old
        self.bind(self.other.pk)
        self.proof = self.seal("2")
        self.profile = self.unrelated
        self.assertNotEqual(self.post(self.old, "print_register").status_code, 302)
        self.assertNotContains(self.client.get(self.url(self.old)), 'value="print_register"')
        self.step("design", **dict(self.design_data(), print_note="Independent print"))
        self.proof = self.seal("3")
        self.register()

    def test_same_name_same_sku_valid_independent_customer_scope_and_new_unconfirmed_proof(self):
        self.register()
        other = self.new_order("OTHER", self.other)
        self.profile = self.unrelated
        self.assertContains(self.post(other), "没有可核对的有效版本")
        self.assertEqual(self.post(other, "print_withdraw").status_code, 409)
        self.profile = OwnerCustomerProfile.objects.get(owner=self.owner, customer=self.buyer)
        self.assertContains(self.post(self.new), "ART-01")
        self.order = self.old
        self.seal("2", decision="待客户确认")
        self.assertNotIn(b"ART-01", self.post(self.new).content)
        self.assertNotEqual(self.post(self.old, "print_register").status_code, 302)
        self.assertNotContains(self.client.get(self.url(self.new)), "PrivatePrint")

    def test_wrong_market_cannot_withdraw_and_expiry_includes_the_due_date(self):
        self.register(valid_until=flow.day(5))
        wrong = self.new_order("OTHER-MARKET", self.buyer, "Other")
        self.assertEqual(self.post(wrong, "print_withdraw").status_code, 409)
        self.assertContains(self.post(self.new), "ART-01")
        late = self.new_order("AFTER", self.buyer)
        late.due = flow.day(6)
        late.save()
        self.assertNotIn(b"ART-01", self.post(late).content)
        self.assertEqual(self.post(late, "print_withdraw").status_code, 302)
        self.assertNotIn(b"ART-01", self.post(self.new).content)
        self.assertNotContains(self.client.get(self.url(self.new)), "PrivatePrint")
        self.assertNotEqual(self.post(self.old, "print_register").status_code, 302)

    def test_paused_or_unlinked_customer_gets_no_lookup_or_text_suggestions(self):
        self.register()
        self.profile.details["outreach"] = "stop"
        self.profile.save(update_fields=["details"])
        self.assertNotContains(self.client.get(self.url(self.new)), 'value="print_lookup"')
        self.assertEqual(self.post(self.new).status_code, 409)
        self.profile.details.pop("outreach")
        self.profile.save(update_fields=["details"])
        self.order = self.new
        self.bind("unlink")
        self.assertEqual(self.post(self.new).status_code, 409)
        page = self.client.get(self.url(self.new))
        self.assertNotContains(page, 'value="print_lookup"')
        self.assertNotContains(page, "PrivatePrint")

    def test_withdrawal_requires_a_new_seal_even_on_another_order_for_the_same_style(self):
        self.register()
        self.step("design", **dict(self.design_data(), print_note="Earlier repeat printing"))
        earlier = self.seal("1")
        self.assertGreater(earlier.pk, self.proof.pk)
        self.assertContains(self.client.get(self.url(self.new)), 'value="print_register"')
        self.assertEqual(self.post(self.old, "print_withdraw").status_code, 302)
        self.profile.refresh_from_db()
        before = (self.profile.revision, self.profile.details)
        lookup = self.post(self.new)
        self.assertNotContains(lookup, "ART-01")
        with self.subTest(scope="withdrawal explains the next step"):
            self.assertContains(lookup, "撤回后重新确认")
        with self.subTest(scope="earlier seal is no longer a choice"):
            self.assertNotContains(self.client.get(self.url(self.new)), 'value="print_register"')
        # Use a fresh profile revision. A stale-form rejection alone would not stop this.
        denied = self.post(self.new, "print_register", seal=earlier.pk)
        self.assertContains(denied, "撤回后重新确认封样")
        self.profile.refresh_from_db()
        self.assertEqual((self.profile.revision, self.profile.details), before)
        self.assertNotContains(self.post(self.old), "ART-01")
        fresh = self.seal("2")
        # An unrelated profile edit after the new seal must not move the withdrawal time.
        self.profile.details["country"] = "Synthetic"
        self.profile.revision += 1
        self.profile.save()
        self.assertContains(self.client.get(self.url(self.new)), f'value="{fresh.pk}"')
        self.assertEqual(self.post(self.new, "print_register", seal=fresh.pk, artwork_code="ART-02",
                                   print_code="PLATE-02", permission_code="NEW-02").status_code, 302)
        view = self.post(self.old)
        self.assertContains(view, "ART-02")
        self.assertNotContains(view, "ART-01")
        self.assertNotContains(view, "NEW-02")

    def test_undated_withdrawal_is_conservative_and_does_not_block_another_style(self):
        self.register()
        self.step("design", **self.design_data())
        earlier = self.seal("1")
        self.step("design", **dict(self.design_data(), item="B"))
        other = self.step("sample", action="proof", item="B", version="1", decision="确认封样",
                          location="Independent", checkpoint="Independent", evidence="Confirmed B")
        self.assertEqual(self.post(self.old, "print_withdraw").status_code, 302)
        self.profile.refresh_from_db()
        # Legacy records only retained the original proof ID and the withdrawal flag.
        self.profile.details["print_references"][-1].pop("withdrawn_at", None)
        self.profile.save()
        page = self.client.get(self.url(self.new))
        self.assertEqual([value for value, _ in page.context["print_form"].fields["seal"].choices if value],
                         [str(other.pk)])
        self.assertContains(self.post(self.new, "print_register", seal=earlier.pk), "撤回后重新确认封样")
        fresh = self.seal("2")
        self.assertEqual(self.post(self.new, "print_register", seal=fresh.pk, permission_code="NEW-03").status_code, 302)

    def test_no_fallback_after_replacement_withdrawal_or_expiry(self):
        self.register()
        self.order = self.old
        self.proof = self.seal("2")
        self.assertNotIn(b"ART-01", self.post(self.new).content)
        self.register(artwork_code="ART-02", print_code="PLATE-02", permission_code="APPROVAL-02")
        page = self.post(self.new)
        self.assertContains(page, "ART-02")
        self.assertNotContains(page, "ART-01")
        later = self.new_order("LATER", self.buyer)
        later.due = flow.day(16)
        later.save()
        self.assertNotIn(b"ART-02", self.post(later).content)
        with patch("enterprise_portal.trade_artwork.timezone.localdate", return_value=flow.day(16)):
            self.assertNotIn(b"ART-02", self.post(self.new).content)
        self.assertEqual(self.post(self.new, "print_withdraw").status_code, 302)
        page = self.post(self.new)
        for code in ("ART-01", "ART-02"):
            self.assertNotIn(code.encode(), page.content)

    def test_revised_design_or_source_rebound_to_same_name_invalidates_reference(self):
        self.register()
        self.order = self.old
        self.step("design", **dict(self.design_data(), print_note="New print"))
        self.assertNotIn(b"ART-01", self.post(self.new).content)
        self.assertNotContains(self.client.get(self.url(self.old)), 'value="print_register"')
        self.proof = self.seal("2")
        self.register(artwork_code="ART-02")
        self.bind(self.other.pk)
        self.assertNotIn(b"ART-02", self.post(self.new).content)
        self.bind(self.buyer.pk)
        self.assertNotIn(b"ART-02", self.post(self.new).content)

    def test_evidence_format_confirmation_revision_and_csrf_are_enforced(self):
        for invalid in (dict(artwork_code="C:/private/a.jpg"), dict(print_code="https://example.invalid"),
                        dict(permission_code=""), dict(confirm="off"), dict(valid_until=flow.day(-1)),
                        dict(seal=self.design.pk), dict(print_code=["P1", "P2"]), dict(arbitrary="value")):
            with self.subTest(invalid=invalid):
                self.assertNotEqual(self.post(self.old, "print_register", **invalid).status_code, 302)
        self.profile.refresh_from_db()
        self.assertNotIn("print_references", self.profile.details)
        self.assertEqual(self.post(self.old, "print_register", csrfmiddlewaretoken="").status_code, 403)
        self.register()
        self.assertEqual(self.post(self.old, "print_register").status_code, 409)
        self.assertEqual(self.post(self.old, "print_register", print_scope=f"{self.profile.pk}:1").status_code, 409)
        self.assertEqual(self.post(self.new, revision=self.new.revision - 1).status_code, 409)
        self.assertNotIn(b"ART-01", self.post(self.new, confirm="").content)
        self.assertNotIn(b"ART-01", self.post(self.new, ref_sku="B").content)

    def test_private_profile_edits_keep_references_and_archive_or_merge_hides_them(self):
        self.register()
        url = reverse("enterprise-workbench-customer-detail", args=[self.buyer.pk])
        self.assertNotContains(self.client.get(url), "APPROVAL-01")
        result = self.client.post(url, dict(operation="save_profile", revision=2, status="active",
                                            csrfmiddlewaretoken=self.csrf))
        self.assertEqual(result.status_code, 302)
        self.assertContains(self.post(self.new), "ART-01")
        self.profile.archived = True
        self.profile.save(update_fields=["archived"])
        self.assertNotIn(b"ART-01", self.post(self.new).content)
        self.profile.archived = False
        self.profile.save(update_fields=["archived"])
        self.buyer.merged_into = self.other
        self.buyer.save()
        self.assertNotIn(b"ART-01", self.post(self.new).content)

    def test_other_owner_and_assigned_designer_cannot_see_or_record_permissions(self):
        self.register()
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(self.url(self.new)).status_code, 404)
        member = User.objects.create_user("design-member")
        TradeAssignment.objects.create(order=self.new, member=member, duty="design")
        staff = EmailVerifiedClient()
        staff.force_login(member)
        task = self.url(self.new).replace(self.ops, reverse("enterprise-trade-tasks"))
        self.assertNotContains(staff.get(task), "print_lookup")
        self.assertEqual(staff.post(task, {"action": "print_lookup", "confirm": "on"}).status_code, 403)
        self.assertEqual(staff.get(self.url(self.new)).status_code, 403)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.revision, 2)
