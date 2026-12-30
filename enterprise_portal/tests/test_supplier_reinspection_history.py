"""Synthetic, read-only cross-checks around actual Django stock and claim forms."""
from decimal import Decimal

from django.urls import reverse

from enterprise_portal.models import TradeContact
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from enterprise_portal.trade_logic import state
from . import test_trade_handoff as flow


class ReinspectionHistoryTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step_url = flow.TradeHandoffTests.step_url
    step = flow.TradeHandoffTests.step

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        flow.TradeHandoffTests.pricing_case(self)
        self.stock = self.step_url("stock")
        self.directory = self.ops + "?directory=suppliers"
        self.urls = {}
        for rank, code in enumerate(("M", "N"), 1):
            vendor = "Synthetic " + code
            card = TradeContact.objects.create(owner=self.owner, kind="suppliers", label=vendor,
                                               specialty="Ribbon", source="Fixture", status="合作中")
            self.urls[code] = self.directory + f"&quality_history={card.pk}"
            self.step("material", item="A", material=code, category="标准件", spare=0, vendor=vendor,
                      name="带", purchase="PO-" + code, tax="含税", arrival=flow.day(-5), sequence=rank,
                      checks="对样", unit="码", unit_price=2, usage=1)
        self.approval = self.step("review", decision="核对通过", sample="样", note="模拟核对")
        self.lot = dict(material="M", movement="到货验收", day=flow.day(-3), amount=60, bad=0,
                        location="库", note="Count", lot="AA", lot_units=20, draw_pct=10, drawn=2,
                        failed=1, allowed_bad=0, inspection_rule="对样")

    def amounts(self, m, n=0):
        snapshot = state(self.order)
        self.assertTrue(snapshot["approved"])
        self.assertEqual(list(self.order.steps.filter(kind="review")), [self.approval])
        self.assertEqual((snapshot["paid"], snapshot["outflow"]), (0, 0))
        self.assertFalse(self.order.steps.filter(kind__in=["payment", "complaint"]).exists())
        for key, value in (("M", m), ("N", n)):
            row = snapshot["materials"][key]
            self.assertEqual((row.received, row.available), (value, value))
        return snapshot

    @staticmethod
    def claim(first, **changes):
        fields = dict(action="claim", receipt=first.pk, issue="Colour", remedy="调换", contact="Fixture",
                      deadline=flow.day(), status="待复验", expected=200, repaid=0, offset=0)
        fields.update(changes)
        return fields

    def test_cumulative_history_survives_return_correction_and_reversal(self):
        first = self.step("stock", **self.lot)
        self.amounts(0)
        opening = self.step("stock", **self.claim(first))
        recheck = self.step("stock", **dict(self.lot, failed=0, bad=2, day=flow.day(-2), lot="aa"))
        self.amounts(58)
        fields = self.claim(first, prior=opening.pk, status="已结案", repaid=50, offset=150,
                            result_note="Checked", payment_proof="Evidence-one")
        closed = self.step("stock", **fields)
        prior_page = self.client.get(self.urls["M"])
        self.assertContains(prior_page, f"入库依据 #{recheck.pk}")
        self.assertContains(prior_page, f"处理记录 #{closed.pk}")
        self.assertContains(prior_page, "返回供应商名录")
        listing = self.client.get(self.directory)
        self.assertContains(listing, self.urls["M"].split("&")[-1])
        reopened = self.client.get(self.urls["M"])
        self.assertContains(reopened, f"order={self.order.pk}&amp;tab=stock#claim")
        stock = self.client.get(self.stock)
        self.assertContains(stock, f"claim={first.pk}#claim")
        editing = self.client.get(self.stock + f"&claim={first.pk}")
        form = editing.context["claim_form"]
        self.assertEqual(form["prior"].value(), str(closed.pk))
        self.assertNotIn(str(recheck.pk), dict(form.fields["receipt"].choices))
        revise = dict(fields, prior=closed.pk, status="待追偿", expected=180, offset=20, repaid=50)
        self.step("stock", "重开请填写原因", **revise)
        corrected = self.step("stock", **dict(revise, change_note="Adjust application"))
        self.step("stock", "请从原记录点更新", **dict(revise, change_note="Retry"))
        reverse_fields = dict(revise, prior=corrected.pk, repaid=0, offset=0, payment_proof="")
        self.step("stock", "下调原金额", **reverse_fields)
        reversed_row = self.step("stock", **dict(reverse_fields, change_note="Reverse entries"))
        snapshot = self.amounts(58)
        self.assertEqual(snapshot["claims"], {str(first.pk): reversed_row})
        records = snapshot["groups"]["claim"]
        self.assertEqual(records, [opening, closed, corrected, reversed_row])
        values = [(200, 0, 0, 200), (200, 50, 150, 0), (180, 50, 20, 110), (180, 0, 0, 180)]
        before = self.order.steps.count()
        stock = self.client.get(self.stock)
        current = self.client.get(self.urls["M"])
        self.assertEqual(self.order.steps.count(), before)
        self.assertContains(current, f"处理记录 #{reversed_row.pk}")
        self.assertNotContains(current, "Evidence-one")
        self.assertContains(current, "本批合格入库 58 码", count=1)
        history = stock.content.decode().split("历次处理和凭据", 1)[1].split("</details>", 1)[0]
        self.assertIn("Adjust application", history)
        self.assertIn("Reverse entries", history)
        lines = []
        for row, expected in zip(records, values):
            saved = tuple(Decimal(row.details[k]) for k in ("expected", "repaid", "offset", "outstanding"))
            self.assertEqual(saved, expected)
            lines.append("要求 %s 元，实收 %s 元，抵扣 %s 元，差额 %s 元" % expected)
        self.observed = dict(stock=58, chronological=values, rows=len(records),
                             request_visible=lines[0] in history, cash_ledger_changes=0)
        self.assertTrue(self.observed["request_visible"], "historical request and difference omitted")
        self.assertIn("累计数", history)
        for row, line in zip(records, lines):
            part = history.split(f"处理记录 #{row.pk} ", 1)[1].split("</p>", 1)[0]
            self.assertIn(line, part)
        positions = [history.index(f"处理记录 #{r.pk} ") for r in reversed(records)]
        self.assertEqual(positions, sorted(positions))
        self.assertContains(stock, f"最新处理记录 #{reversed_row.pk}")
        self.assertContains(prior_page, "差额 0 元")
        self.assertContains(current, "差额 180 元")

    def test_independent_lots_and_factories_and_return_reconcile(self):
        first = self.step("stock", **self.lot)
        second = self.step("stock", **dict(self.lot, lot="BB", amount=40))
        other = self.step("stock", **dict(self.lot, material="N", amount=45, bad=1, failed=0))
        self.amounts(0, 44)
        self.step("stock", "保持原实点数量", **dict(self.lot, amount=61, failed=0))
        self.step("stock", "不能早于上次检查", **dict(self.lot, day=flow.day(-4), failed=0))
        accepted = dict(self.lot, lot="aa", bad=2, day=flow.day(-1), failed=0)
        revision = self.order.revision
        passed = self.step("stock", **accepted)
        replay = self.client.post(self.stock, dict(accepted, revision=revision, csrfmiddlewaretoken=self.csrf))
        self.assertContains(replay, "本单已更新")
        self.step("stock", "不能重复验收", **accepted)
        back = dict(material="M", day=flow.day(), movement="整批退回", lot="BB", amount=40,
                    location="库", note="Return BB", bad=0)
        self.step("stock", "只能退回", **dict(back, lot="AA", amount=60))
        returned = self.step("stock", **back)
        self.step("stock", "不能重复验收", **dict(self.lot, lot="bb", amount=40, failed=0))
        self.step("stock", **self.claim(first, expected=90, repaid=10, offset=5, payment_proof="A"))
        self.step("stock", **self.claim(other, expected=300, repaid=200, offset=100, payment_proof="N"))
        s = self.amounts(58, 44)
        self.assertEqual(s["groups"]["stock"], [first, second, other, passed, returned])
        a, b = [self.client.get(self.urls[key]) for key in ("M", "N")]
        batches = a.context["history"][0]["batches"]
        self.assertEqual([[e.pk for e in row["events"]] for row in batches],
                         [[first.pk, passed.pk], [second.pk, returned.pk]])
        self.assertEqual([row["credit"]["amount"] for row in batches], [58, 0])
        self.assertNotIn("claim", batches[1])
        self.assertContains(a, "本批合格入库 58 码", count=1)
        self.assertContains(a, "本批合格入库 0 码", count=1)
        self.assertContains(a, "退回或复检通过均不表示已追回款项")
        self.assertNotContains(a, "PO-N")
        self.assertNotContains(b, "PO-M")
        self.assertContains(b, "本批合格入库 44 码", count=1)
        self.assertContains(b, f"首次收货 #{other.pk}")
        self.observed = dict(stock=[58,44], lot_credits=[58,0,44], duplicate_rows=0,
                             current_difference="差额 75 元" in a.content.decode())
        self.assertTrue(self.observed["current_difference"], "supplier difference omitted")
        self.assertContains(b, "差额 0 元", count=1)
        self.assertNotContains(b, "差额 75 元")
        self.assertContains(a, "实点 60 码", count=2)
        self.assertContains(a, "退回数量 40 码", count=1)

    def test_untagged_receipts_keep_distinct_claims_and_access(self):
        data = dict(material="M", day=flow.day(-1), movement="到货验收", amount="1.25",
                    bad=0, location="库", note="Each")
        left, right = [self.step("stock", **data) for _ in range(2)]
        self.step("stock", **self.claim(left, expected=10))
        self.step("stock", **self.claim(right, expected=15))
        self.amounts(Decimal("2.50"))
        page = self.client.get(self.urls["M"])
        self.assertContains(page, "本批合格入库 1.25 码", count=2)
        self.assertEqual([(b["receipt"].pk, Decimal(b["claim"].details["expected"]))
                          for b in page.context["history"][0]["batches"]], [(left.pk, 10), (right.pk, 15)])
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(self.urls["M"]).status_code, 404)
        self.assertNotContains(peer.get(self.stock), "PO-M", status_code=404)
        registrar = EmailVerifiedClient()
        registrar.force_login(self.registrar)
        self.assertNotContains(registrar.get(self.urls["M"]), "PO-M", status_code=403)
        self.observed = dict(untagged_count=2, stock="2.50", claims=[10,15], peer=404)

    def test_legacy_partial_amounts_are_neither_inferred_nor_zeroed(self):
        source = self.step("stock", **self.lot)
        opened = self.step("stock", **self.claim(source))
        legacy = {k: v for k, v in opened.details.items() if k not in ("outstanding", "expected")}
        legacy.update(repaid=0, offset="0", change_note="<b>Missing evidence</b>")
        row = self.order.steps.create(kind="claim", actor=self.owner, details=legacy)
        self.assertEqual(self.amounts(0)["claims"][str(source.pk)], row)
        quality = self.client.get(self.urls["M"])
        stock = self.client.get(self.stock)
        self.assertContains(quality, f"处理记录 #{row.pk}")
        self.assertContains(quality, "&lt;b&gt;Missing evidence&lt;/b&gt;")
        self.assertNotContains(stock, "<b>Missing evidence</b>")
        line = "要求 待核对，实收 0 元，抵扣 0 元，差额 待核对"
        self.observed = dict(legacy_visible=line in quality.content.decode(), stock=0)
        self.assertTrue(self.observed["legacy_visible"], "legacy missing fields presented as empty amounts")
        self.assertContains(stock, line, count=2)
        self.assertNotContains(quality, "差额 0 元")
