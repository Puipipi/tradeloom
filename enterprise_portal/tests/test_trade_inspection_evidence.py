"""Required outgoing evidence is specific to the order and style."""
from collections import defaultdict
from decimal import Decimal
from types import SimpleNamespace

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase
from django.utils import timezone

from enterprise_portal.trade_forms import step_form
from enterprise_portal.trade_logic import state, validate


class OutgoingEvidenceTests(SimpleTestCase):
    def setUp(self):
        self.order = SimpleNamespace(carton_limit=None, due=timezone.localdate())
        self.design = dict(item="A", qty=10)
        self.snapshot = dict(items={"A": SimpleNamespace(details=self.design)}, materials={},
                             groups=defaultdict(list), shipment="",
                             plans={"1": SimpleNamespace(details={"item": "A"}, left=0)})

    def submit(self, **values):
        payload = dict(item="A", day=timezone.localdate(), checked=5, defects=0, decision="通过", note="抽检")
        payload.update(values)
        form = step_form("quality", {"item": [("A", "A")]}, payload)
        self.assertTrue(form.is_valid(), form.errors.as_data())
        return validate(self.order, form.cleaned_data, "quality", self.snapshot)

    def test_explicit_limit_requires_weight_without_mandating_unrelated_checks(self):
        self.order.carton_limit = Decimal("12.5")
        with self.assertRaisesMessage(ValidationError, "最重一箱"):
            self.submit()
        with self.assertRaisesMessage(ValidationError, "实测毛重超过"):
            self.submit(measured_gross="12.500001")
        self.assertEqual(self.submit(measured_gross="12.5")["measured_gross"], "12.5")

    def test_registered_barcodes_are_style_specific_and_require_matching_scans(self):
        self.snapshot["items"]["B"] = SimpleNamespace(details={"item": "B", "code": "4006381333931"})
        self.submit()
        self.design["carton_code"] = "5901234123457"
        with self.assertRaisesMessage(ValidationError, "外箱条码"):
            self.submit()
        carton = dict(scan_carton_code="5901 2341 23457")
        self.assertEqual(self.submit(**carton)["scan_carton_code"], "5901234123457")
        self.design["code"] = "0123456789012"
        with self.assertRaisesMessage(ValidationError, "单件条码"):
            self.submit(**carton)
        with self.assertRaisesMessage(ValidationError, "单件条码与款式记录不符"):
            self.submit(**carton, scan_code="4006381333931")
        self.assertEqual(self.submit(**carton, scan_code="0123 4567 89012")["scan_code"], "0123456789012")

    def test_rework_can_be_logged_without_a_scan_but_cannot_pass_without_new_evidence(self):
        self.order.carton_limit = Decimal("20")
        self.design["code"] = "LOT-A"
        failure = self.submit(decision="待返工", defects=1)
        self.snapshot["groups"]["quality"].append(SimpleNamespace(pk=8, details=failure))
        with self.assertRaisesMessage(ValidationError, "单件条码"):
            self.submit(decision="复检通过")
        with self.assertRaisesMessage(ValidationError, "最重一箱"):
            self.submit(decision="复检通过", scan_code="LOT-A")
        passed = self.submit(decision="复检通过", scan_code="LOT-A", measured_gross="18")
        self.assertEqual(passed["rework_from"], 8)

    def test_unconfigured_style_keeps_short_form_and_previous_records_readable(self):
        passed = self.submit()
        self.assertNotIn("inspected", passed)
        with self.assertRaisesMessage(ValidationError, "请逐项选择"):
            self.submit(wire="符合")
        with self.assertRaisesMessage(ValidationError, "请逐项选择"):
            self.submit(measured_gross="15")
        prior = SimpleNamespace(kind="quality", pk=2, details=passed.copy())
        design = SimpleNamespace(kind="design", pk=1, details=self.design)
        self.order.steps = SimpleNamespace(all=lambda: [design, prior])
        self.order.carton_limit = Decimal("14")
        self.assertIn("请补测箱重", state(self.order)["items"]["A"].pending)
        self.assertEqual(state(self.order)["groups"]["quality"][0].details, passed)
        with self.assertRaisesMessage(ValidationError, "最重一箱"):
            self.submit()
