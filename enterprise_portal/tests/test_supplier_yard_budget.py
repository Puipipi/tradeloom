"""A quoted material allowance must never alter supplier quantities or stored replies."""
from decimal import Decimal, ROUND_CEILING, localcontext
from types import SimpleNamespace
from uuid import uuid4

from django.urls import reverse

from enterprise_portal.models import BusinessQuoteDraft, OwnerQuoteSourcing
from enterprise_portal.owner_supplier_quotes import supplier_tier_cost
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_quote import defaults, quote_data
from . import test_owner_supplier_quotes as existing


class SupplierYardBudgetTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(existing.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = existing.OwnerSupplierQuoteTests.verified_client
    post = staticmethod(existing.OwnerSupplierQuoteTests.post)
    reply_fields = existing.OwnerSupplierQuoteTests.reply_fields
    add_reply = existing.OwnerSupplierQuoteTests.add_reply
    quote_fields = existing.OwnerSupplierQuoteTests.quote_fields

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()

    def _source(self, unit="m", first="91.44", second=""):
        fields = dict(csrfmiddlewaretoken=self.csrf, action="create_sourcing", request_key=uuid4().hex,
                      customer_label="Synthetic", item_label="Ribbon", quote_unit=unit, specification="38mm 酒红",
                      mode="stock", quantity_1=first, quantity_2=second, quantity_3="", quantity_4="", quantity_5="")
        page = self.post(self.client, reverse("enterprise-owner-quote-sourcing"), fields)
        self.assertEqual(page.status_code, 302)
        self.source = OwnerQuoteSourcing.objects.get(owner=self.owner, request_key=fields["request_key"])
        self.url = page.url

    def _save(self, fields):
        page = self.post(self.client, self.url, fields)
        self.assertEqual(page.status_code, 302)
        draft = BusinessQuoteDraft.objects.get(owner=self.owner, create_request_key=fields["request_key"])
        return draft.revisions.get(revision=1), page.url

    def test_budget_replaces_goods_conversion_once_and_keeps_real_material_usage(self):
        self._source()
        reply = self.add_reply(self.client, self.csrf, self.source)
        fields = self.quote_fields(self.csrf, self.source, reply)
        version, path = self._save(dict(fields, budget_yards_per_metre="1.1"))
        row, = version.snapshot["supplier_basis"]["tiers"]
        self.assertEqual(row["budget_yards_per_metre"], "1.1")
        self.assertEqual(row["terms"], reply.terms)
        tier, = version.snapshot["calculation"]["tiers"]
        with localcontext() as context:
            context.prec = 60
            exact = (Decimal(235) / Decimal("91.44")).quantize(Decimal("1e-28"), rounding=ROUND_CEILING)
            # 2 CNY/yd x 1.1 yd/m x 1.10 tax + (10 freight + 5 sample fee) / 91.44 m.
            budget = (Decimal("2.42") + 15 / Decimal("91.44")).quantize(Decimal("1e-28"), rounding=ROUND_CEILING)
        self.assertEqual(supplier_tier_cost(self.source.requirements, reply.terms, "91.44"), exact)
        self.assertEqual(Decimal(row["physical_unit_cost"]), exact)
        self.assertEqual(Decimal(tier["unit_cost"]), budget)
        self.assertEqual(row["unit_cost"], tier["unit_cost"])
        self.assertEqual((tier["quantity"], tier["unit_price"]), ("91.44", "3.24"))
        material = defaults(quote_data(version, 1), "material", {
            "items": {"A": SimpleNamespace(details={"qty": "100"})}, "materials": {}, "firm_costs": {},
        })
        self.assertEqual((material["unit"], material["usage"], material["unit_price"]), ("码", "1", "2"))
        view = self.client.get(path)
        self.assertContains(view, "预算系数 1.1 码/米")
        self.assertContains(view, row["physical_unit_cost"])
        self.assertContains(view, row["unit_cost"])
        self.assertContains(view, "1 码 = 0.9144 米")

    def test_old_post_blank_and_later_versions_preserve_the_original_quote(self):
        self._source()
        reply = self.add_reply(self.client, self.csrf, self.source)
        fields = self.quote_fields(self.csrf, self.source, reply)
        original, old_path = self._save(fields)
        prior = original.snapshot
        blank, path = self._save(dict(fields, budget_yards_per_metre=""))
        self.assertEqual((path, blank.pk), (old_path, original.pk))
        self.assertEqual(prior["calculation"]["tiers"][0]["unit_price"], "3.22")
        self.assertNotIn("budget_yards_per_metre", prior["supplier_basis"]["tiers"][0])
        self.assertEqual(self.post(self.client, self.url, dict(fields, budget_yards_per_metre="1.1")).status_code, 409)
        next_fields = dict(fields, request_key=uuid4().hex, budget_yards_per_metre="1.1")
        new, new_path = self._save(next_fields)
        self.assertNotEqual(new.draft_id, original.draft_id)
        self.assertEqual(self._save(dict(next_fields, budget_yards_per_metre="1.10"))[1], new_path)
        for change in ("", "1.12"):
            self.assertEqual(self.post(self.client, self.url, dict(next_fields, budget_yards_per_metre=change)).status_code, 409)
        original.refresh_from_db()
        self.assertEqual(original.snapshot, prior)
        self.assertNotContains(self.client.get(old_path), "预算系数 1.1 码/米")
        self.assertEqual(BusinessQuoteDraft.objects.count(), 2)

    def test_mixed_tiers_adjust_only_selected_yard_terms(self):
        self._source(first="100", second="200")
        terms = dict(tax_basis="included", tax_rate="", freight="0", sample_fee="0")
        yard = self.add_reply(self.client, self.csrf, self.source, quantity="100", unit_price="1.8288", **terms)
        metre = self.add_reply(self.client, self.csrf, self.source, quantity="200", unit="m", **terms)
        fields = self.quote_fields(self.csrf, self.source, yard)
        fields.update(quantity_1="100", quantity_2="200", margin_2="20", reply_2=str(metre.pk))
        version, path = self._save(dict(fields, budget_yards_per_metre="1.1"))
        first, second = version.snapshot["supplier_basis"]["tiers"]
        self.assertEqual(Decimal(first["physical_unit_cost"]), Decimal("2"))
        self.assertEqual(Decimal(first["unit_cost"]), Decimal("2.01168"))
        self.assertEqual(Decimal(second["unit_cost"]), Decimal("2"))
        self.assertNotIn("budget_yards_per_metre", second)
        self.assertEqual([x["unit_price"] for x in version.snapshot["calculation"]["tiers"]], ["2.52", "2.50"])
        self.assertContains(self.client.get(path), "预算系数 1.1 码/米", count=1)

    def test_optional_control_and_invalid_factors_and_duplicate_fields(self):
        self._source()
        reply = self.add_reply(self.client, self.csrf, self.source)
        fields = self.quote_fields(self.csrf, self.source, reply)
        page = self.client.get(self.url)
        self.assertContains(page, 'name="budget_yards_per_metre"', count=1)
        self.assertContains(page, "留空按 1 码 = 0.9144 米精确换算")
        self.assertNotContains(page, 'name="budget_yards_per_metre" value="1.1"')
        for bad in ("0", "-1", "1.0936", "1.09361329", "1.100000001", "11", "NaN", "1e2",
                    "1.1 yd", ["1.1", "1.2"]):
            with self.subTest(bad=bad):
                result = self.post(self.client, self.url, dict(fields, budget_yards_per_metre=bad))
                self.assertEqual(result.status_code, 400)
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        self._save(dict(fields, budget_yards_per_metre="1.09361330"))

    def test_reverse_units_same_units_and_pieces_cannot_use_the_factor(self):
        for target, unit in (("yd", "m"), ("yd", "yd"), ("m", "m"), ("pc", "pc")):
            with self.subTest(target=target, unit=unit):
                self._source(unit=target)
                reply = self.add_reply(self.client, self.csrf, self.source, unit=unit, min_quantity="1", moq_per_color="1")
                self.assertNotContains(self.client.get(self.url), 'name="budget_yards_per_metre"')
                fields = self.quote_fields(self.csrf, self.source, reply)
                page = self.post(self.client, self.url, dict(fields, budget_yards_per_metre="1.1"))
                self.assertEqual(page.status_code, 400)
                self.assertContains(page, "按米报价且供应商按码计价", status_code=400)
        self.assertFalse(BusinessQuoteDraft.objects.exists())

    def test_conservative_budget_does_not_make_an_ineligible_quantity_reach_moq(self):
        self._source(first="91.43999999")
        reply = self.add_reply(self.client, self.csrf, self.source, quantity="91.43999999")
        fields = self.quote_fields(self.csrf, self.source, reply)
        response = self.post(self.client, self.url, dict(fields, quantity_1="91.43999999", budget_yards_per_metre="1.1"))
        self.assertContains(response, "低于供应商最低数量", status_code=400)
        self.assertFalse(BusinessQuoteDraft.objects.exists())
