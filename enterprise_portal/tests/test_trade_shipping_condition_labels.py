"""Conditional shipping instructions must agree with the existing save rules."""
import re

from django.urls import reverse

from enterprise_portal.models import TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_forms import SECTIONS
from . import test_trade_handoff as flow


class ShippingConditionLabelTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="SHIP-LABEL", customer="模拟",
                                               currency="CNY", due=flow.day(14))

    def booking(self):
        self.step("ship", stage="已订舱", day=flow.day(-2), ref="SIM", note="模拟")
        return dict(action="transport", voyage="模拟船", departure=flow.day(3),
                    arrival_port=flow.day(9), transport_evidence="模拟订舱")

    def refused(self, tab, message, **values):
        revision = self.order.revision
        count = self.order.steps.count()
        page = self.client.post(self.step_url(tab), dict(values, revision=revision, csrfmiddlewaretoken=self.csrf))
        self.assertContains(page, message)
        self.order.refresh_from_db()
        self.assertEqual((self.order.revision, self.order.steps.count()), (revision, count))
        return page

    def labels(self, pages, kind, fields, instruction, optional):
        for page in pages:
            form = page.context["form" if kind == "pack" else kind + "_form"]
            labels = re.findall(r"<label\b[^>]*>([^<]+)", page.content.decode())
            self.assertIn(form.fields[optional].label + "（选填）", labels)
            for key in fields:
                self.assertFalse(form.fields[key].required)
                self.assertFalse(getattr(SECTIONS[kind][1][key], "required_when", ""))
                self.assertNotIn("required", form[key].as_widget().split(">")[0].split())
            names = [form.fields[k].label for k in fields]
            self.assertEqual([s for s in labels if any(s.startswith(n + "（") for n in names)],
                             [n + "（" + instruction + "）" for n in names])

    def test_policy_details_only_for_obtained_policy(self):
        self.booking()
        url = self.step_url("ship")
        pages = [self.client.get(url)]
        data = dict(action="transit", expected=flow.day(9), route="按原计划", tracking_source="模拟船期")
        self.step("ship", **data, insurance="对方办理")
        self.step("ship", "保费留空", **data, insurance="待确认", premium=7)
        policy = dict(data, insurance="已取得保单", insurer="模拟保险", policy_ref="P-1")
        for key in ("insurer", "policy_ref"):
            pages.append(self.refused("ship", "已取得保单请填写保险机构", **dict(policy, **{key: ""})))
        self.step("ship", **policy)
        pages.append(self.client.get(url))
        self.assertContains(pages[-1], "P-1")
        self.labels(pages, "transit", ("insurer", "policy_ref"), "选择“已取得保单”时必填", "premium")

    def test_gate_details_only_when_actual_gate_time_is_given(self):
        data = self.booking()
        url = self.step_url("ship")
        pages = [self.client.get(url)]
        self.step("ship", **data, gate_due=f"{flow.day(1)}T12:00")
        gate = dict(data, gate_in=f"{flow.day(-1)}T10:00", truck="模拟承运", warehouse="甲仓", gate_ticket="G-1")
        keys = ("truck", "warehouse", "gate_ticket")
        for key in keys:
            pages.append(self.refused("ship", "已进仓请补齐", **dict(gate, **{key: ""})))
        self.step("ship", **gate)
        pages.append(self.client.get(url))
        self.assertContains(pages[-1], "G-1")
        self.labels(pages, "transport", keys, "填写“实际进仓”时必填", "gate_in")

    def test_weighing_group_may_be_omitted_but_not_partial(self):
        data = self.booking()
        url = self.step_url("ship")
        pages = [self.client.get(url)]
        self.step("ship", **data, weight_due=f"{flow.day(1)}T12:00")
        weight = dict(weighed=f"{flow.day(-1)}T10:00", weight_kg="25.5", weight_ticket="W-1")
        for key, value in weight.items():
            pages.append(self.refused("ship", "请一并填写过磅时间", **data, **{key: value}))
        self.step("ship", **data, **weight)
        pages.append(self.client.get(url))
        self.assertContains(pages[-1], "25.5 kg · W-1")
        self.labels(pages, "transport", tuple(weight), "过磅时间、重量和磅单号填一项就要填齐", "weight_due")

    def test_tail_weights_only_for_partial_cartons(self):
        for item, qty in (("FULL", 120), ("PART", 121)):
            self.step("design", item=item, name="织带", request="模拟", spec="蓝色", color="蓝",
                      qty=qty, per_box=24, sample="S")
        url = self.step_url("pack")
        pages = [self.client.get(url)]
        pack = dict(length=50, width=40, height=30, net=4, gross=5, marks="模拟")
        self.step("pack", item="FULL", first=1, confirmed_marks="on", **pack)
        tail = dict(pack, item="PART", first=6, tail_net="0.2", tail_gross="0.3")
        for key in ("tail_net", "tail_gross"):
            pages.append(self.refused("pack", "非整箱需要核实", action="preview_marks", **dict(tail, **{key: ""})))
        self.step("pack", confirmed_marks="on", **tail)
        pages.append(self.client.get(url))
        self.assertContains(pages[-1], "净重 20.2 kg，毛重 25.3 kg")
        self.labels(pages, "pack", ("tail_net", "tail_gross"), "最后一箱未装满时必填", "volume")
