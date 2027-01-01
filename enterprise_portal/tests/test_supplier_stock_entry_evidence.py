"""A Stock Entry can agree numerically without identifying a purchase or an inspection."""
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.urls import reverse

from enterprise_portal.models import TradeContact
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from workbench.erpnext.client import ErpNextClient
from . import test_trade_handoff as flow


class StockEntryEvidenceTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.listing = reverse("enterprise-erpnext-records")
        self.detail = reverse("enterprise-erpnext-record")
        self.adapter = ErpNextClient(SimpleNamespace(base_url="https://synthetic.invalid", instance_id="offline"))
        self.factory = self.enterContext(patch("workbench.erpnext.api._client_from_settings", return_value=self.adapter))
        self.get_json = self.enterContext(patch.object(self.adapter, "_request_json"))
        self.lines = [dict(item_code="A", qty=58, transfer_qty=58, uom=unit) for unit in ("米", "码")]
        self.get_json.side_effect = self.transport

    def transport(self, method, url, **kwargs):
        self.assertEqual(method, "GET")
        base = "https://synthetic.invalid/api/resource/Stock%20Entry"
        if url == base:
            return {"data": [{"name": "SYN-1"}, {"name": "SYN-2"}]}
        self.assertIn(url, [base + "/SYN-1", base + "/SYN-2"])
        return {"data": {"name": url.rsplit("/", 1)[1], "items": self.lines}}

    def read_stock(self, name="SYN-1"):
        response = self.client.get(self.detail, dict(doctype="Stock Entry", name=name))
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["doctype"], "Stock Entry")
        self.assertEqual(data["external_ref"]["name"], name)
        self.assertEqual(data["data"], dict(name=name, items=self.lines))
        return data

    def prepare_order(self):
        flow.TradeHandoffTests.pricing_case(self)
        card = TradeContact.objects.create(owner=self.owner, kind="suppliers", label="Synthetic",
                                           specialty="Ribbon", status="合作中", source="Fixture")
        self.url = self.ops + f"?directory=suppliers&quality_history={card.pk}"
        for i, (code, unit) in enumerate((("M1", "码"), ("M2", "米")), 1):
            self.step("material", item="A", material=code, category="标准件", spare=0, vendor=card.label,
                      name="Ribbon", purchase="PO-" + code, tax="含税", arrival=flow.day(-4),
                      sequence=i, checks="对样", unit=unit, unit_price=2, usage=1)
        self.review = self.step("review", decision="核对通过", sample="样", note="Synthetic")
        self.credits = []

    def check_local(self, yards, metres):
        snapshot = state(self.order)
        self.assertTrue(snapshot["approved"])
        self.assertEqual(snapshot["groups"]["review"], [self.review])
        self.assertEqual((snapshot["paid"], snapshot["outflow"]), (0, 0))
        for code, unit, qty in (("M1", "码", yards), ("M2", "米", metres)):
            m = snapshot["materials"][code]
            self.assertEqual((m.details["unit"], m.received, m.available), (unit, qty, qty))
        self.credits.append([int(snapshot["materials"][key].received) for key in ("M1", "M2")])
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "SYN-1")
        self.assertNotContains(page, "Stock Entry")
        return page, page.context["history"][0]["batches"]

    def test_identical_readback_before_receipts_during_hold_and_after_correction(self):
        self.prepare_order()
        initial = self.read_stock()
        self.assertEqual(self.check_local(0, 0)[1], [])
        source = dict(material="M1", movement="到货验收", day=flow.day(-3), amount=60, bad=0,
                      location="仓", note="Count", lot="LOT-Y", lot_units=20, draw_pct=10,
                      drawn=2, failed=1, allowed_bad=0, inspection_rule="对样")
        first = self.step("stock", **source)
        second = self.step("stock", **dict(source, material="M2", lot="LOT-M", amount=58, failed=0))
        self.assertEqual(self.read_stock(), initial)
        held, batches = self.check_local(0, 58)
        self.assertIsNone(batches[0]["credit"]["event"])
        self.assertContains(held, "本批合格入库 0 码")
        self.assertContains(held, "本批合格入库 58 米")
        claim = dict(action="claim", receipt=first.pk, issue="Colour", remedy="调换", contact="Fixture",
                     deadline=flow.day(), status="待复验", expected=80, repaid=0, offset=0)
        opened = self.step("stock", **claim)
        passed = self.step("stock", **dict(source, lot="lot-y", day=flow.day(-1), bad=2, failed=0))
        self.assertEqual(self.read_stock(), initial)
        accepted, _ = self.check_local(58, 58)
        self.assertContains(accepted, "差额 80 元")
        self.assertContains(self.client.get(self.ops + "?directory=suppliers"), self.url.split("&")[-1])
        corrected = self.step("stock", **dict(claim, prior=opened.pk, status="待追偿", expected=70,
                              repaid=10, offset=5, payment_proof="Fixture", change_note="Correct request"))
        revision = self.order.revision
        self.assertEqual(self.read_stock(), initial)
        page, batches = self.check_local(58, 58)
        self.assertEqual(len(batches), 2)
        for batch, original, event, code, lot, unit in (
                (batches[0], first, passed, "M1", "LOT-Y", "码"),
                (batches[1], second, second, "M2", "LOT-M", "米")):
            mat = batch["material"].details
            self.assertEqual((mat["item"], mat["purchase"], mat["unit"]), ("A", "PO-" + code, unit))
            self.assertEqual((batch["receipt"], original.details["lot"]), (original, lot))
            self.assertEqual((batch["credit"]["event"], batch["credit"]["amount"]), (event, Decimal(58)))
            self.assertContains(page, f"采购单 PO-{code} · A / {code} · {lot} · 首次收货 #{original.pk}")
            self.assertContains(page, f"本批合格入库 58 {unit} · 入库依据 #{event.pk}", count=1)
        self.assertEqual(batches[0]["claim"].pk, corrected.pk)
        self.assertNotIn("claim", batches[1])
        self.assertContains(page, "要求 70 元，实收 10 元，抵扣 5 元，差额 55 元", count=1)
        self.assertEqual(list(self.order.steps.filter(kind="stock")), [first, second, passed])
        self.assertEqual(list(self.order.steps.filter(kind="claim")), [opened, corrected])
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(self.url).status_code, 404)
        self.order.refresh_from_db()
        self.assertEqual(self.order.revision, revision)
        self.assertEqual(self.get_json.call_count, 4)
        claim_amounts = [int(Decimal(corrected.details[key])) for key in ("expected", "repaid", "offset", "outstanding")]
        self.observed = dict(local=self.credits, units=[b["material"].details["unit"] for b in batches],
                             lots=[b["receipt"].details["lot"] for b in batches],
                             identical_reads=self.get_json.call_count, claim=claim_amounts, peer=404)

    def test_stock_entry_does_not_supply_a_missing_inspection_decision(self):
        self.prepare_order()
        self.step("stock", material="M1", movement="到货验收", day=flow.day(), amount=58,
                  bad=0, location="仓", note="Count")
        before, batches = self.check_local(58, 0)
        self.assertFalse(batches[0]["receipt"].details.get("inspection"))
        self.read_stock()
        after, _ = self.check_local(58, 0)
        for page in (before, after):
            # Exclude the page-level warning about reinspection and financial recovery.
            batch = page.content.decode().split("<details open>", 1)[1].split("</details>", 1)[0]
            self.assertIn("到货验收 · 未记抽检结论", batch)
            self.assertNotIn("验收通过", batch)
            self.assertNotIn("复检通过", batch)
            self.assertNotIn("采购已核实", batch)
        self.assertFalse(self.order.steps.filter(kind="claim").exists())
        self.observed = dict(local=self.credits, recorded_inspection=False, claims=0)

    def test_stock_entry_identity_is_only_the_stock_document(self):
        for kind in ("Purchase Receipt", "Quality Inspection"):
            for path, params in ((self.listing, {}), (self.detail, {"name": "SYN-1"})):
                response = self.client.get(path, dict(doctype=kind, **params))
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json(), {"ok": False, "error_code": "invalid_arguments"})
        registrar = EmailVerifiedClient()
        registrar.force_login(self.registrar)
        for path in (self.listing, self.detail):
            self.assertEqual(registrar.get(path, dict(doctype="Stock Entry", name="SYN-1")).status_code, 403)
        self.factory.assert_not_called()
        self.get_json.assert_not_called()
        listing = self.client.get(self.listing, dict(doctype="Stock Entry", limit=20, offset=0)).json()
        self.assertEqual([r["data"]["name"] for r in listing["records"]], ["SYN-1", "SYN-2"])
        a, b = self.read_stock(), self.read_stock("SYN-2")
        self.assertEqual(a["data"]["items"], b["data"]["items"])
        self.assertNotEqual(a["external_ref"], b["external_ref"])
        self.assertEqual(self.get_json.call_count, 3)
        with patch("workbench.erpnext.api.connection_status", return_value={"status":"connected"}):
            pane = self.client.get(reverse("enterprise-erpnext-status"))
        self.assertContains(pane, "按需读取出入库单据与明细，不显示实时库存余额。这里只能查看。")
        self.stock_html, self.json_reads = pane.content, [listing, a, b]
        self.observed = dict(stock_entries=2, same_item_lines=True, unsupported=[422]*4, registrar=[403]*2)
