"""Conditional guidance on original and rejected customer and supplier cases."""
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_complaint_trace as trace


class ClaimLabelTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(trace.ComplaintTraceTests.setUpTestData.__func__)
    verified_client = trace.ComplaintTraceTests.verified_client
    step_url = trace.ComplaintTraceTests.step_url
    step = trace.ComplaintTraceTests.step
    shipment = trace.ComplaintTraceTests.shipment

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.receipt, _ = self.shipment("LABELS")

    def check_labels(self, page, kind):
        hints = {
            "complaint": {"follow_up": "未结案必填，结案不保存", "outcome": "结案必填", "change": "结案后修改必填"},
            "claim": {"result_note": "结案必填", "payment_proof": "有实收或抵扣时必填",
                      "change_note": "下调金额、结案后修改或差额结案时必填"},
        }
        self.assertEqual(page.status_code, 200)
        for name, hint in hints[kind].items():
            field = page.context[kind + "_form"][name]
            self.assertFalse(field.field.required)
            self.assertNotIn(" required", str(field))
            self.assertEqual(getattr(field.field, "required_when", ""), hint)
            self.assertContains(page, f"{field.label}（{hint}）")
            self.assertNotContains(page, f"{field.label}（选填）")

    def reject(self, tab, data, error):
        before = self.order.revision, self.order.steps.count()
        page = self.client.post(self.step_url(tab), dict(data, revision=self.order.revision,
                                                         csrfmiddlewaretoken=self.csrf))
        self.check_labels(page, data["action"])
        form = page.context[data["action"] + "_form"]
        self.assertIn(error, " ".join(form.non_field_errors()))
        self.assertEqual(form["issue"].value(), data["issue"])
        self.order.refresh_from_db()
        self.assertEqual((self.order.revision, self.order.steps.count()), before)

    def test_complaint_open_close_and_reopen(self):
        self.check_labels(self.client.get(self.step_url("pack")), "complaint")
        data = dict(action="complaint", case_no="C1", box=22, reported=timezone.localdate(), affected=1,
                    contact="甲", issue="短码", replacement=0, credit=0, status="待核实")
        self.reject("pack", data, "请填写跟进日期")
        first = self.step("pack", follow_up=timezone.localdate(), **data)
        data.update(status="已结案", prior=first.pk)
        self.reject("pack", data, "客户认可")
        closed = self.step("pack", outcome="已认可", **data)
        self.assertFalse(closed.details.get("follow_up"))
        data.update(status="处理中", prior=closed.pk, follow_up=timezone.localdate())
        self.reject("pack", data, "更正已结案客诉")
        self.assertEqual(self.step("pack", change="补充反馈", **data).details["status"], "处理中")

    def test_claim_proof_adjustments_and_settlement(self):
        self.check_labels(self.client.get(self.step_url("stock")), "claim")
        data = dict(action="claim", receipt=self.receipt.pk, issue="短码", remedy="调换", contact="乙",
                    deadline=timezone.localdate(), expected=100, repaid=0, offset=0, status="待整改")
        first = self.step("stock", **data)
        data.update(prior=first.pk, status="待追偿")
        for key in ("repaid", "offset"):
            self.reject("stock", dict(data, **{key: 10}), "到账或抵扣凭据")
        self.reject("stock", dict(data, expected=80), "下调原金额")
        data.update(status="已结案", offset=100, payment_proof="模拟凭据")
        self.reject("stock", data, "复验或处理结果")
        data.update(result_note="已核实")
        self.reject("stock", dict(data, offset=80), "差额处理依据")
        closed = self.step("stock", **data)
        self.assertFalse(closed.details.get("change_note"))
        self.reject("stock", dict(data, prior=closed.pk, status="待复验"), "更正或重开")
