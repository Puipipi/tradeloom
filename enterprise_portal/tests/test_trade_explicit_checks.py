"""Only an explicit, unambiguous browser check should confirm a trade action."""
from django.http import QueryDict
from django.test import SimpleTestCase

from enterprise_portal.trade_bom import BillTrial
from enterprise_portal.trade_evidence import FileForm
from enterprise_portal.trade_forms import CartonLimitChange, step_form
from enterprise_portal.trade_price_trial import PurchaseTaxTrial


class ExplicitTradeCheckTests(SimpleTestCase):
    def test_no_refund_assumption_without_one_checked_box(self):
        for values in ([], ["off"], ["0"], ["off", "on"], ["on", "on"], ["on"]):
            with self.subTest(values=values):
                data = QueryDict("base_quote=105&invoiced=113&net_basis=100&refund_pct=9", mutable=True)
                data.setlist("refund_checked", values)
                form = PurchaseTaxTrial(data)
                self.assertTrue(form.is_valid(), form.errors)
                verified = values == ["on"]
                self.assertEqual(form.result["refund"], 9 if verified else None)
                self.assertEqual(form.result["net"], 104 if verified else 113)

    def test_only_single_check_confirms_each_exception_or_review(self):
        for values in ([], ["off"], ["0"], ["on", "on"], ["off", "on"], ["on"]):
            data = QueryDict(mutable=True)
            for key in ("confirmed", "confirm_file", "rolls", "other_barcodes", "same_basis", "checked", "confirm"):
                data.setlist(key, values)
            for form, key in (
                (CartonLimitChange(data), "confirmed"),
                (FileForm(data), "confirm_file"),
                (BillTrial(data, {"items": {}}), "rolls"),
                (step_form("design", {}, data), "other_barcodes"),
                (step_form("precheck", {}, data), "same_basis"),
                (step_form("reuse", {}, data), "checked"),
                (step_form("draft", {}, data), "confirm"),
            ):
                with self.subTest(field=key, values=values):
                    # Inspect the bound field separately from unrelated required values.
                    self.assertIs(form[key].value(), values == ["on"])
                    if form.fields[key].required:
                        self.assertEqual(key in form.errors, values != ["on"])
