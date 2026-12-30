from datetime import timedelta
from decimal import Decimal, ROUND_CEILING, localcontext
import re
from urllib.parse import urlencode
from uuid import uuid4
from unittest.mock import patch

from django.contrib.auth.models import Group, Permission, User
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import (
    BusinessQuoteDraft, BusinessQuoteRevision, OwnerQuoteSourcing, OwnerSupplierReply,
)
from enterprise_portal.owner_quotes import OwnerQuoteError, revise_quote
from enterprise_portal.owner_supplier_quotes import create_customer_quote
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase


class OwnerSupplierQuoteTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        owner_group = Group.objects.create(name="企业老板")
        registrar_group = Group.objects.create(name="工厂登记员")
        grants = Permission.objects.filter(content_type__app_label="enterprise_portal",
            codename__in=("view_business_data", "view_all_enterpriseentry"))
        owner_group.permissions.add(*grants)
        registrar_group.permissions.add(*grants)
        cls.owner = User.objects.create_user(username="supplier-owner", email="supplier-owner@example.test")
        cls.other_owner = User.objects.create_user(username="supplier-other", email="supplier-other@example.test")
        cls.registrar = User.objects.create_user(username="supplier-registrar", email="supplier-registrar@example.test")
        cls.owner.groups.add(owner_group)
        cls.other_owner.groups.add(owner_group)
        cls.registrar.groups.add(registrar_group)

    def verified_client(self, user=None):
        client = EmailVerifiedClient(enforce_csrf_checks=True)
        client.force_login(user or self.owner)
        page = client.get(reverse("enterprise-owner-quote-sourcing"))
        token = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content).group(1).decode()
        return client, token

    @staticmethod
    def post(client, route, fields):
        return client.post(route, urlencode(fields, doseq=True), content_type="application/x-www-form-urlencoded")

    def create_sourcing(self, client, csrf, *, quantity="91.44", owner=None, mode="stock", second=""):
        fields = {"csrfmiddlewaretoken": csrf, "action": "create_sourcing", "request_key": uuid4().hex,
            "customer_label": "测试客户 A", "item_label": "38mm 罗纹带", "quote_unit": "m",
            "specification": "38mm 酒红", "mode": mode, "quantity_1": quantity,
            "quantity_2": second, "quantity_3": "", "quantity_4": "", "quantity_5": ""}
        response = self.post(client, reverse("enterprise-owner-quote-sourcing"), fields)
        self.assertEqual(response.status_code, 302, response.content[:1000])
        sourcing = OwnerQuoteSourcing.objects.get(owner=owner or self.owner, request_key=fields["request_key"])
        self.assertEqual(sourcing.rfq_text.endswith("尚未发送。"), True)
        return sourcing, response["Location"]

    def reply_fields(self, csrf, sourcing, *, quantity="91.44", **changes):
        terms = {"csrfmiddlewaretoken": csrf, "action": "add_reply", "request_key": uuid4().hex,
            "supplier": "合成供应商甲", "reference": "Q-20261211-01", "source": "测试报价单第 3 行",
            "source_date": timezone.localdate().isoformat(),
            "valid_until": (timezone.localdate() + timedelta(days=14)).isoformat(),
            "unit": "yd", "currency": "CNY", "unit_price": "2", "min_quantity": "100",
            "moq_per_color": "100", "tax_basis": "excluded", "tax_rate": "0.1",
            "freight": "10", "sample_fee": "5", "sample_fee_included_in_quote": "yes",
            "sample_terms": "供应商报价明确另收并同意本档计入", "lead_time": "7 天",
            "mode": "stock", "specification": "38mm 酒红", "applies_to": [quantity]}
        terms.update(changes)
        return terms

    def add_reply(self, client, csrf, sourcing, **changes):
        fields = self.reply_fields(csrf, sourcing, **changes)
        response = self.post(client, reverse("enterprise-owner-quote-sourcing-detail", args=[sourcing.pk]), fields)
        self.assertEqual(response.status_code, 302, response.content[:1000])
        return OwnerSupplierReply.objects.get(owner=self.owner, sourcing=sourcing, request_key=fields["request_key"])

    def test_older_sourcing_requests_are_reachable_and_private(self):
        client, csrf = self.verified_client()
        first, detail = self.create_sourcing(client, csrf)
        url = reverse("enterprise-owner-quote-sourcing")
        self.assertNotContains(client.get(url), "询价记录翻页")
        for index in range(51):
            OwnerQuoteSourcing.objects.create(
                owner=self.other_owner if index == 0 else self.owner,
                request_key=uuid4().hex, payload_digest=first.payload_digest,
                requirements=dict(first.requirements, item_label=f"其他款式-{index:02d}"),
                rfq_text="仅用于分页核对",
            )
        recent = client.get(url)
        self.assertContains(recent, "?sourcing_page=2#my-inquiries")
        self.assertNotContains(recent, detail)
        previous = client.get(url, {"sourcing_page": "2"})
        self.assertContains(previous, detail)
        self.assertContains(previous, "?sourcing_page=1#my-inquiries")
        self.assertNotContains(previous, "其他款式-00")
        self.assertNotContains(previous, "其他款式-50")
        self.assertContains(client.get(detail), "第 2 页，共 2 页")
        self.assertContains(client.get(url, {"sourcing_page": 99}), detail)
        self.assertEqual(OwnerQuoteSourcing.objects.filter(owner=self.owner).count(), 51)

    def test_sourcing_pagination_does_not_relax_source_checks(self):
        client, csrf = self.verified_client()
        _, detail = self.create_sourcing(client, csrf)
        url = reverse("enterprise-owner-quote-sourcing")
        for query in ("sourcing_page=0", "sourcing_page=-1", "sourcing_page=1&sourcing_page=2",
                      "sourcing_page=1&design=1", "sourcing_page=1&review=bad", "sourcing_page=1e2"):
            with self.subTest(query=query):
                self.assertEqual(client.get(url + "?" + query).status_code, 400)
        self.assertEqual(client.get(detail + "?sourcing_page=1&history=1").status_code, 400)
        self.assertEqual(self.post(client, url + "?sourcing_page=2", {"csrfmiddlewaretoken": csrf}).status_code, 400)
        registrar = EmailVerifiedClient()
        registrar.force_login(self.registrar)
        self.assertEqual(registrar.get(url + "?sourcing_page=2").status_code, 403)

    def test_saved_inquiry_prioritizes_the_draft_and_uses_business_labels(self):
        client, csrf = self.verified_client()
        sourcing, url = self.create_sourcing(client, csrf)
        page = client.get(url)
        self.assertContains(page, "<h2>38mm 罗纹带 · 询价草稿</h2>")
        self.assertContains(page, "38mm 酒红 · 现货 · 91.44 m")
        self.assertContains(page, "<details><summary>另建一份询价</summary>")
        self.assertNotContains(page, f"询价 {sourcing.pk}</h2>")
        self.assertNotContains(client.get(reverse("enterprise-owner-quote-sourcing")), "另建一份询价")
        self.add_reply(client, csrf, sourcing, freight="0")
        page = client.get(url)
        self.assertContains(page, "单色起订量")
        self.assertNotContains(page, " · stock · ")

    def test_saved_reply_returns_to_comparison_with_private_one_time_confirmation(self):
        client, csrf = self.verified_client()
        sourcing, url = self.create_sourcing(client, csrf)
        fields = self.reply_fields(csrf, sourcing)
        message = "供应商回复已保存"
        for _ in range(2):
            response = self.post(client, url, fields)
            self.assertEqual(response.status_code, 302)
            self.assertRegex(response.url, "^" + re.escape(url) + r"\?save_receipt=[0-9a-f]{32}#supplier-comparison$")
            target = response.url.split("#")[0]
            other, _ = self.verified_client(self.other_owner)
            self.assertEqual(other.get(target).status_code, 404)
            self.assertNotContains(client.get(url + "?save_receipt=" + "a" * 32), message)
            page = client.get(target)
            self.assertContains(page, message, count=1)
            self.assertContains(page, 'id="supplier-comparison" tabindex="-1"', count=1)
            self.assertContains(page, "继续追加回复")
            self.assertContains(page, "合成供应商甲")
            self.assertNotContains(client.get(target), message)
            self.assertEqual(sourcing.replies.count(), 1)
        for suffix in ("&history=1", "&save_receipt=" + "b" * 32):
            self.assertEqual(client.get(target + suffix).status_code, 400)
        self.assertEqual(client.get(url + "?save_receipt=bad").status_code, 400)
        self.assertEqual(self.post(client, target, fields).status_code, 400)
        self.assertNotContains(self.post(client, url, dict(fields, freight="")), message, status_code=400)
        self.assertEqual(sourcing.replies.count(), 1)

    def test_tier_price_instructions_only_when_choosing_between_quantities(self):
        client, csrf = self.verified_client()
        _, one = self.create_sourcing(client, csrf)
        single = client.get(one)
        self.assertNotContains(single, "reply-tier-help")
        self.assertContains(single, 'name="applies_to" value="91.44" checked')
        sourcing, multiple = self.create_sourcing(client, csrf, second="270")
        missing = self.reply_fields(csrf, sourcing, applies_to=[])
        failed = self.post(client, multiple, missing)
        self.assertContains(failed, "请在「适用数量档」中至少勾选一档", status_code=400)
        self.assertFalse(sourcing.replies.exists())
        for count in range(3):
            page = client.get(multiple)
            self.assertNotRegex(page.content.decode(), r'name="applies_to"[^>]*checked')
            self.assertContains(page, 'id="reply-tier-help"', count=1)
            self.assertContains(page, 'aria-describedby="reply-tier-help"', count=1)
            self.assertContains(page, "单价不同，请分次追加回复")
            self.assertContains(page, "只勾选本次单价适用的数量档")
            self.assertContains(page, 'id="supplier-comparison"', count=int(bool(count)))
            self.assertContains(page, "enterprise_portal/trade-section-links.js", count=1)
            self.assertContains(page, 'href="#supplier-comparison"', count=int(bool(count)))
            if count:
                self.assertContains(page, f"已登记 {count} 条回复，查看比较")
            if count < 2:
                self.add_reply(client, csrf, sourcing, reference=f"Q-{count}", quantity=("91.44", "270")[count])

    def test_missing_reply_link_only_identifies_tiers_without_eligible_offers(self):
        client, csrf = self.verified_client()
        sourcing, url = self.create_sourcing(client, csrf, second="270")
        self.add_reply(client, csrf, sourcing)
        page = client.get(url)
        self.assertContains(page, '270 m 暂无可选回复。', count=1)
        self.assertNotContains(page, '91.44 m 暂无可选回复。')
        self.assertContains(page, '按凭据追加供应商回复</a>', count=1)
        self.add_reply(client, csrf, sourcing, quantity="270", reference="Q-02")
        complete = client.get(url)
        self.assertNotContains(complete, '暂无可选回复。')
        self.assertNotContains(complete, '按凭据追加供应商回复</a>')

    def test_reply_numbers_match_comparison_even_when_a_reply_is_ineligible(self):
        client, csrf = self.verified_client()
        sourcing, url = self.create_sourcing(client, csrf)
        for freight in ("8", "9", "10"):
            self.add_reply(client, csrf, sourcing, freight=freight)
        self.add_reply(client, csrf, sourcing, min_quantity="200")
        page = client.get(url)
        replies = page.context["replies"]
        self.assertEqual(len(replies), 4)
        self.assertContains(page, 'aria-labelledby="tier-1 tier-reply-1"', count=1)
        self.assertContains(page, 'aria-labelledby="tier-1 tier-margin-1"', count=1)
        self.assertContains(page, 'id="reply-until"', count=1)
        self.assertContains(page, 'id="quote-until"', count=1)
        self.assertContains(page, 'id="quote-expiry"', count=1)
        self.assertContains(page, 'data-valid-until="', count=3)
        self.assertContains(page, 'name="valid_until" required aria-describedby=', count=2)
        self.assertContains(page, " · 有效至 ", count=3)
        for index, reply in enumerate(replies, 1):
            self.assertContains(page, f"<td>回复 {index} · 合成供应商甲 · Q-20261211-01", count=1)
            if reply.terms["min_quantity"] == "200":
                self.assertNotContains(page, f'<option value="{reply.pk}"')
            else:
                expiry = reply.terms["valid_until"]
                self.assertContains(page, f'<option value="{reply.pk}" data-valid-until="{expiry}">回复 {index} · 有效至 {expiry} · ', count=1)

    def test_reply_starts_with_the_saved_dye_requirement(self):
        client, csrf = self.verified_client()
        sourcing, url = self.create_sourcing(client, csrf, mode="dye")
        page = client.get(url)
        self.assertContains(page, '<option value="dye" selected>按确认规格染色</option>', count=1)
        self.assertContains(page, "38mm 酒红 · 按确认规格染色 · 91.44 m")
        self.assertEqual(sourcing.requirements["mode"], "dye")

    def test_supplier_reply_form_includes_required_freight(self):
        client, csrf = self.verified_client()
        sourcing, url = self.create_sourcing(client, csrf)
        page = client.get(url)
        self.assertContains(page, '<input name="freight" inputmode="decimal" required>', html=True)
        reply = self.add_reply(client, csrf, sourcing, freight="0")
        self.assertEqual(reply.terms["freight"], "0")

    def quote_fields(self, csrf, sourcing, reply, *, valid_days=5):
        return {"csrfmiddlewaretoken": csrf, "action": "create_customer_quote", "request_key": uuid4().hex,
            "quote_currency": "CNY", "valid_until": (timezone.localdate() + timedelta(days=valid_days)).isoformat(),
            "price_precision": "2", "quantity_1": "91.44", "margin_1": "20", "reply_1": str(reply.pk),
            **{f"{key}_{i}": "" for i in range(2, 6) for key in ("quantity", "margin", "reply")}}

    def test_supplier_response_to_normal_quote_preserves_arithmetic_and_provenance(self):
        client, csrf = self.verified_client()
        sourcing, url = self.create_sourcing(client, csrf)
        self.assertContains(client.get(url), "可复制询价草稿")
        reply = self.add_reply(client, csrf, sourcing)
        detail = client.get(url)
        self.assertContains(detail, "合成供应商甲")
        self.assertContains(detail, "按已选回复创建正式个人报价草稿")
        create_fields = self.quote_fields(csrf, sourcing, reply)
        created = self.post(client, url, create_fields)
        self.assertEqual(created.status_code, 302, created.content[:1000])
        with patch("enterprise_portal.owner_supplier_quotes.timezone.localdate",
                   return_value=timezone.localdate() + timedelta(days=20)):
            replay = self.post(client, url, create_fields)
        self.assertEqual(replay.status_code, 302)
        self.assertEqual(replay["Location"], created["Location"])
        draft = BusinessQuoteDraft.objects.get(owner=self.owner)
        self.assertEqual(BusinessQuoteDraft.objects.filter(owner=self.owner).count(), 1)
        revision = draft.revisions.get(revision=1)
        basis = revision.snapshot["supplier_basis"]
        self.assertEqual(basis["tiers"][0]["reply_id"], str(reply.pk))
        self.assertEqual(basis["tiers"][0]["terms"]["reference"], "Q-20261211-01")
        with localcontext() as context:
            context.prec = 60
            exact_cost = (Decimal(235) / Decimal("91.44")).quantize(Decimal("1e-28"), rounding=ROUND_CEILING)
        stored_cost = Decimal(revision.snapshot["calculation"]["tiers"][0]["unit_cost"])
        self.assertEqual(stored_cost, exact_cost)
        self.assertEqual(revision.snapshot["calculation"]["tiers"][0]["unit_price"], "3.22")
        readback = client.get(created["Location"])
        self.assertContains(readback, "供应商成本来源（不可变快照）")
        self.assertContains(readback, "明确分摊至本报价成本")
        self.assertEqual(OwnerSupplierReply.objects.filter(sourcing=sourcing).count(), 1)

    def test_history_prices_group_by_quantity_and_currency_and_keep_old_replies_out(self):
        client, csrf = self.verified_client()
        older, _ = self.create_sourcing(client, csrf, quantity="91.440")
        self.add_reply(client, csrf, older, quantity="91.440", reference="旧价",
            source_date=(timezone.localdate()-timedelta(days=12)).isoformat(),
            valid_until=(timezone.localdate()-timedelta(days=1)).isoformat(), unit_price="1")
        larger, _ = self.create_sourcing(client, csrf, quantity="120")
        self.add_reply(client, csrf, larger, quantity="120", reference="不同数量")
        sourcing, url = self.create_sourcing(client, csrf)
        self.add_reply(client, csrf, sourcing)
        self.add_reply(client, csrf, sourcing, supplier="乙厂", reference="含税单价",
                       tax_basis="included", unit="m", min_quantity="1", moq_per_color="1",
                       sample_fee="0", freight="0")
        blocked = self.add_reply(client, csrf, sourcing, supplier="丙厂", reference="起订不足", min_quantity="101")
        self.add_reply(client, csrf, sourcing, currency="USD")
        selection = client.get(url)
        self.assertContains(selection, "看同规格历史报价")
        self.assertNotContains(selection, f'<option value="{blocked.pk}">')
        self.assertContains(selection, "各数量档均不适用")
        result = client.get(url+"?history=1")
        self.assertContains(result, "旧价")
        self.assertNotContains(result, "不同数量")
        self.assertContains(result, "起订量")
        self.assertContains(result, "<polyline", count=1)
        cny, usd = result.context["groups"]
        self.assertEqual(usd["currency"], "USD")
        self.assertEqual(len(usd["offered"]), 1)
        self.assertEqual([r["terms"]["supplier"] for r in cny["offered"]], ["乙厂", "合成供应商甲"])
        self.assertEqual(cny["offered"][0]["price"], "2.000000")
        self.assertEqual(cny["offered"][1]["price"], str((Decimal(235) / Decimal("91.44")).quantize(
            Decimal("0.000001"), rounding=ROUND_CEILING)))
        self.assertEqual(cny["trends"][0]["count"], 2)
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        other, _ = self.verified_client(self.other_owner)
        self.assertEqual(other.get(url+"?history=1").status_code, 404)
        self.assertEqual(client.get(url+"?history=1&history=1").status_code, 400)

    def test_precision_moq_boundary_and_ineligible_quantity(self):
        client, csrf = self.verified_client()
        sourcing, _ = self.create_sourcing(client, csrf)
        reply = self.add_reply(client, csrf, sourcing)
        base = self.quote_fields(csrf, sourcing, reply)
        # 91.44 m equals exactly 100 yd; comparison happens in metres before division.
        create_customer_quote(self.owner, sourcing.pk, {k: v for k, v in base.items() if k != "csrfmiddlewaretoken"},
                              selected_replies={"91.44": str(reply.pk)})
        bad = {**base, "request_key": uuid4().hex, "quantity_1": "91.4399"}
        with self.assertRaisesRegex(OwnerQuoteError, "数量档必须与此询价"):
            create_customer_quote(self.owner, sourcing.pk, {k: v for k, v in bad.items() if k != "csrfmiddlewaretoken"},
                                  selected_replies={"91.4399": str(reply.pk)})
        below_moq_source, _ = self.create_sourcing(client, csrf, quantity="90")
        reply2 = self.add_reply(client, csrf, below_moq_source, quantity="90")
        bad_quote = self.quote_fields(csrf, below_moq_source, reply2)
        bad_quote["quantity_1"] = "90"
        bad_quote["request_key"] = uuid4().hex
        with self.assertRaisesRegex(OwnerQuoteError, "低于供应商最低数量"):
            create_customer_quote(self.owner, below_moq_source.pk,
                {k: v for k, v in bad_quote.items() if k != "csrfmiddlewaretoken"},
                selected_replies={"90": str(reply2.pk)})

    def test_foreign_stale_currency_precision_and_separate_sample_are_rejected(self):
        client, csrf = self.verified_client()
        sourcing, _ = self.create_sourcing(client, csrf)
        incomplete = self.reply_fields(csrf, sourcing, tax_rate="")
        missing_tax = self.post(client, reverse("enterprise-owner-quote-sourcing-detail", args=[sourcing.pk]), incomplete)
        self.assertEqual(missing_tax.status_code, 400)
        self.assertFalse(OwnerSupplierReply.objects.filter(sourcing=sourcing).exists())
        reply = self.add_reply(client, csrf, sourcing)
        data = {k: v for k, v in self.quote_fields(csrf, sourcing, reply).items() if k != "csrfmiddlewaretoken"}
        with self.assertRaisesRegex(OwnerQuoteError, "报价币种"):
            create_customer_quote(self.owner, sourcing.pk, {**data, "quote_currency": "USD"},
                                  selected_replies={"91.44": str(reply.pk)})
        with self.assertRaisesRegex(OwnerQuoteError, "小数精度"):
            create_customer_quote(self.owner, sourcing.pk, {**data, "price_precision": "١"},
                                  selected_replies={"91.44": str(reply.pk)})
        foreign_client, foreign_csrf = self.verified_client(self.other_owner)
        foreign_sourcing, _ = self.create_sourcing(foreign_client, foreign_csrf, owner=self.other_owner)
        foreign_reply = self.reply_fields(foreign_csrf, foreign_sourcing)
        foreign_reply.update({"unit": "m", "min_quantity": "1", "moq_per_color": "1", "applies_to": ["91.44"]})
        foreign_reply_obj, _ = __import__("enterprise_portal.owner_supplier_quotes", fromlist=["add_supplier_reply"]).add_supplier_reply(
            self.other_owner, foreign_sourcing.pk,
            {k: v for k, v in foreign_reply.items() if k not in ("csrfmiddlewaretoken", "applies_to")},
            foreign_reply["applies_to"])
        with self.assertRaises(OwnerQuoteError):
            create_customer_quote(self.owner, sourcing.pk, data, selected_replies={"91.44": str(foreign_reply_obj.pk)})
        no_sample_allocation = self.add_reply(client, csrf, sourcing, request_key=uuid4().hex,
            reference="Q-UNALLOCATED", sample_fee_included_in_quote="no")
        with self.assertRaisesRegex(OwnerQuoteError, "单列样费"):
            create_customer_quote(self.owner, sourcing.pk, {**data, "request_key": uuid4().hex},
                                  selected_replies={"91.44": str(no_sample_allocation.pk)})
        expired = reply.terms.copy()
        expired["valid_until"] = timezone.localdate().isoformat()
        reply.terms = expired
        # Append-only database model refuses updates; test expiry through the captured date boundary instead.
        data["valid_until"] = (timezone.localdate() + timedelta(days=16)).isoformat()
        with patch("enterprise_portal.owner_supplier_quotes.timezone.localdate",
                   return_value=timezone.localdate() + timedelta(days=15)):
            with self.assertRaisesRegex(OwnerQuoteError, "已过期"):
                create_customer_quote(self.owner, sourcing.pk, data, selected_replies={"91.44": str(reply.pk)})

    def test_sourcing_and_reply_history_are_owner_private_and_manual_switch_is_explicit(self):
        client, csrf = self.verified_client()
        sourcing, url = self.create_sourcing(client, csrf)
        reply = self.add_reply(client, csrf, sourcing)
        create_fields = self.quote_fields(csrf, sourcing, reply)
        created = self.post(client, url, create_fields)
        self.assertEqual(created.status_code, 302)
        draft = BusinessQuoteDraft.objects.get(owner=self.owner)
        first = draft.revisions.get(revision=1)
        revise_route = reverse("enterprise-owner-quote-drafts")
        raw = {"customer_label": first.snapshot["customer_label"], "item_label": first.snapshot["item_label"],
            "quote_unit": first.snapshot["quote_unit"], "quote_currency": "CNY",
            "quote_date": first.snapshot["quote_date"], "valid_until": first.snapshot["valid_until"],
            "basis_evidence": first.snapshot["basis_evidence"], "basis_date": first.snapshot["basis_date"],
            "basis_valid_until": first.snapshot["basis_valid_until"], "basis_currency": "CNY", "price_precision": "2",
            "quantity_1": "91.44", "cost_1": "3.00", "margin_1": "20",
            **{f"{field}_{i}": "" for i in range(2, 6) for field in ("quantity", "cost", "margin")}}
        revision_fields = {"csrfmiddlewaretoken": csrf, "action": "revise", "request_key": uuid4().hex,
            "draft_id": str(draft.pk), "expected_revision": "1", **raw}
        self.assertEqual(self.post(client, revise_route, revision_fields).status_code, 409)
        revision_fields["manual_basis_confirmed"] = "yes"
        revised = self.post(client, revise_route, revision_fields)
        self.assertEqual(revised.status_code, 302)
        second = draft.revisions.get(revision=2)
        self.assertNotIn("supplier_basis", second.snapshot)
        self.assertEqual(second.snapshot["pricing_basis"]["type"], "manual_after_supplier.v1")
        replay = self.post(client, revise_route, revision_fields)
        self.assertEqual(replay.status_code, 302)
        self.assertEqual(draft.revisions.count(), 2)
        # Future manual revisions retain a visible switched-basis marker.
        next_fields = {**revision_fields, "request_key": uuid4().hex, "expected_revision": "2",
                       "item_label": "手工修订商品"}
        next_response = self.post(client, revise_route, next_fields)
        self.assertEqual(next_response.status_code, 302)
        self.assertEqual(draft.revisions.get(revision=3).snapshot["pricing_basis"], second.snapshot["pricing_basis"])
        other, _ = self.verified_client(self.other_owner)
        self.assertEqual(other.get(url).status_code, 404)
        self.assertEqual(other.get(f"{reverse('enterprise-owner-quote-drafts')}?draft={draft.pk}").status_code, 404)
