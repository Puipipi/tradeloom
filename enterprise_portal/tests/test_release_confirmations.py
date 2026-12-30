"""The three owner decisions around release need one unambiguous POST."""
from django.core.exceptions import ValidationError
from django.test import RequestFactory, SimpleTestCase
from django.utils import timezone

from enterprise_portal.trade_forms import step_form
from enterprise_portal.trade_payment_review import save_review


class ReleaseConfirmationTests(SimpleTestCase):
    def accepted(self, kind, fields):
        data = RequestFactory().post("/", fields).POST
        form = step_form(kind, {}, data)
        if not form.is_valid():
            return False
        if kind == "bank_review":
            try:
                save_review(form.cleaned_data, {"released": False})
            except ValidationError:
                return False
        return True

    def test_release_and_refund_review_require_one_explicit_confirmation(self):
        hold = dict(buyer_name="买方", buyer_country="甲地", decision="暂缓放单", bank_note="待核实")
        self.assertTrue(self.accepted("bank_review", hold))
        clear = dict(hold, decision="已人工复核", checked_on=timezone.localdate().isoformat(),
                     paying_bank="甲行", paying_country="甲地", receiving_bank="乙行",
                     receiving_country="乙地", source_version="模拟版本")
        for kind, key, fields, extra in (
            ("bank_review", "confirmed_review", clear, {"decision": ["暂缓放单", "已人工复核"]}),
            ("release", "confirm", {"channel": "电放", "proof": "模拟"}, {"channel": ["寄正本", "电放"]}),
            ("cash_review", "confirmed", {"statement": "模拟", "received_total": "99.005"},
             {"received_total": ["100.005", "99.005"]}),
        ):
            with self.subTest(kind=kind):
                valid = fields | {key: "on"}
                self.assertTrue(self.accepted(kind, valid))
                self.assertFalse(self.accepted(kind, fields))
            for value in ("off", "0", "no", ["off", "on"], ["on", "on"]):
                with self.subTest(kind=kind, value=value):
                    self.assertFalse(self.accepted(kind, fields | {key: value}))
            with self.subTest(kind=kind, field=next(iter(extra))):
                self.assertFalse(self.accepted(kind, valid | extra))
