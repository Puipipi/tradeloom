"""Private owner sourcing and material defaults over synthetic physical evidence."""
from decimal import Decimal as D, ROUND_CEILING, localcontext
from types import SimpleNamespace
from uuid import uuid4

from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import OwnerQuoteSourcing, OwnerSupplierReply, BusinessQuoteDraft
from enterprise_portal.owner_quotes import OwnerQuoteError
from enterprise_portal.owner_supplier_quotes import supplier_tier_cost
from enterprise_portal.testing import EmailVerifiedTestCase
from enterprise_portal.trade_quote import quote_data, defaults
from . import test_owner_supplier_quotes as base
from .test_supplier_sourcing_retries import FormFields


class SupplierConversionTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(base.OwnerSupplierQuoteTests.setUpTestData.__func__)
    verified_client = base.OwnerSupplierQuoteTests.verified_client
    post = staticmethod(base.OwnerSupplierQuoteTests.post)
    reply_fields = base.OwnerSupplierQuoteTests.reply_fields
    quote_fields = base.OwnerSupplierQuoteTests.quote_fields

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.day = timezone.localdate().isoformat()
        self.proof = dict(yards_per_kg="29.5", yield_width_mm="38", yield_source="Scale-A",
                          yield_date=self.day, yield_confirmed="yes")

    def source(self, unit="yd", qty="295", width="38"):
        data = dict(csrfmiddlewaretoken=self.csrf, action="create_sourcing", request_key=uuid4().hex,
                    customer_label="Fixture", item_label="Ribbon", quote_unit=unit, specification=width + "mm test",
                    mode="stock", quantity_1=qty, quantity_2="", quantity_3="", quantity_4="", quantity_5="")
        page = self.post(self.client, reverse("enterprise-owner-quote-sourcing"), data)
        self.assertEqual(page.status_code, 302)
        self.rfq = OwnerQuoteSourcing.objects.get(owner=self.owner, request_key=data["request_key"])
        self.url = page.url
        self.qty = qty

    def reply(self, unit="kg", price="96", **changes):
        data = self.reply_fields(self.csrf, self.rfq, quantity=self.qty, specification=self.rfq.requirements["specification"],
                                 unit=unit, unit_price=price, tax_basis="included", tax_rate="", freight="0",
                                 sample_fee="0", min_quantity="10", moq_per_color="10")
        if unit != self.rfq.requirements["quote_unit"] and "kg" in (self.rfq.requirements["quote_unit"], unit):
            data.update(self.proof)
        data.update(changes)
        return data

    def register(self, fields):
        response = self.post(self.client, self.url, fields)
        self.assertEqual(response.status_code, 302, response.context and response.context["error"])
        return OwnerSupplierReply.objects.get(owner=self.owner, request_key=fields["request_key"])

    def quote(self, reply, **changes):
        fields = dict(self.quote_fields(self.csrf, self.rfq, reply), quantity_1=self.qty, margin_1="0")
        fields.update(changes)
        page = self.post(self.client, self.url, fields)
        self.assertEqual(page.status_code, 302, page.context and page.context["error"])
        revision = BusinessQuoteDraft.objects.get(create_request_key=fields["request_key"]).revisions.get()
        return revision, self.client.get(page.url)

    @staticmethod
    def material(revision, qty):
        return defaults(quote_data(revision, 1), "material", {
            "items": {"A": SimpleNamespace(details={"qty": str(qty)})}, "materials": {}, "firm_costs": {}})

    def test_direct_dated_yield_two_widths_and_review(self):
        for width, rate, qty, approx, final in (("38", "29.5", "295", "3.25", "3.26"),
                                                 ("76", "14.75", "147.5", "6.51", "6.51")):
            self.source(width=width, qty=qty)
            page = self.client.get(self.url)
            controls = FormFields(page, "add_reply").fields
            self.assertIn("yield_width_mm", controls)
            self.assertContains(page, 'value="kg"')
            fields = self.reply(yards_per_kg=rate, yield_width_mm=width)
            reply = self.register(fields)
            self.assertEqual(self.register(fields).pk, reply.pk)
            sale = self.client.get(self.url)
            self.assertContains(sale, f"原单价折合约 {approx} CNY/yd")
            self.assertContains(sale, f"{qty} yd 对应 10 kg")
            revision, readback = self.quote(reply)
            self.assertContains(readback, "Scale-A")
            row, = revision.snapshot["supplier_basis"]["tiers"]
            self.assertEqual(row["terms"]["yield_width_mm"], width)
            self.assertEqual(row["terms"]["yield_specification"], width + "mm test")
            with localcontext() as ctx:
                ctx.prec = 64
                exact = (D(96)/D(rate)).quantize(D("1e-28"), rounding=ROUND_CEILING)
            self.assertEqual(D(row["unit_cost"]), exact)
            self.assertEqual(revision.snapshot["calculation"]["tiers"][0]["unit_price"], final)
            self.assertEqual(self.material(revision, 100)["usage"], "0.1")
            self.assertNotIn("usage", self.material(revision, 3))
            self.assertEqual(self.material(revision, 100)["unit"], "公斤")
            self.assertContains(self.client.get(self.url + "?history=1"), format(exact.quantize(D(".000001"), rounding=ROUND_CEILING), "f"))
            self.assertEqual(self.post(self.client, self.url, dict(fields, yield_source="Other")).status_code, 409)

    def test_missing_inconsistent_and_unconfirmed_no_writes(self):
        self.source()
        for changes in (dict(yards_per_kg=""), dict(yards_per_kg="0"), dict(yards_per_kg="NaN"),
                        dict(yield_source=""), dict(yield_date="2099-01-01"), dict(yield_width_mm="76"),
                        dict(yield_confirmed=""), dict(yards_per_kg=["29.5", "14.75"]),
                        dict(yield_width_mm="0"), dict(specification="76mm test"), dict(unit="pc")):
            response = self.post(self.client, self.url, dict(self.reply(), **changes))
            self.assertEqual(response.status_code, 400, changes)
        self.assertFalse(OwnerSupplierReply.objects.exists())
        t = self.register(self.reply()).terms
        for key in ("yield_width_mm", "yield_item", "yield_source", "yield_date", "yield_specification", "yards_per_kg"):
            with self.assertRaises(OwnerQuoteError):
                supplier_tier_cost(self.rfq.requirements, dict(t, **{key: ""}), self.qty)
        self.assertFalse(BusinessQuoteDraft.objects.exists())

    def test_inverse_direct_and_metres_physical_threshold(self):
        for source, price, target, qty, usage, unit in (
                ("yd", "3", "kg", "10", "2.95", "码"), ("m", "3", "kg", "10", "2.69748", "米"),
                ("kg", "96", "m", "269.748", "0.1", "公斤")):
            self.source(target, qty)
            supplier = self.register(self.reply(source, price, freight="12", tax_basis="excluded", tax_rate="0.1"))
            revision, _ = self.quote(supplier)
            tier = revision.snapshot["calculation"]["tiers"][0]
            with localcontext() as ctx:
                ctx.prec = 64
                expected = ((D(usage)*100*D(price)*D("1.1")+12)/D(qty)).quantize(D("1e-28"), rounding=ROUND_CEILING)
            self.assertEqual(D(tier["unit_cost"]), expected)
            material = self.material(revision, 100)
            self.assertEqual((material["usage"], material["unit"]), (usage, unit))
        self.source("yd", "294.99999999")
        low = self.register(self.reply())
        with self.assertRaises(OwnerQuoteError):
            supplier_tier_cost(self.rfq.requirements, low.terms, self.qty)

    def test_table_comparison_vs_safety_preserves_physical_moq(self):
        self.source("m", "91.44")
        reply = self.register(self.reply("yd", "2", min_quantity="100"))
        for options, value in (({}, D(200)/D("91.44")), (dict(worksheet_yards_per_metre="1.0936"), D("2.1872")),
                               (dict(budget_yards_per_metre="1.1"), D("2.2"))):
            revision, page = self.quote(reply, **options)
            tier = revision.snapshot["supplier_basis"]["tiers"][0]
            self.assertAlmostEqual(D(tier["unit_cost"]), value, places=25)
            self.assertEqual(self.material(revision, 100)["usage"], "1")
            if "worksheet_yards_per_metre" in options:
                self.assertContains(page, "按表内近似 1.0936")
                self.assertGreater(D(tier["physical_unit_cost"]), value)
        fields = dict(self.quote_fields(self.csrf, self.rfq, reply), worksheet_yards_per_metre="1.0936")
        for edits in (dict(budget_yards_per_metre="1.1"), dict(worksheet_yards_per_metre="1.15")):
            self.assertEqual(self.post(self.client, self.url, dict(fields, **edits)).status_code, 400)
        self.source("m", "91.43999999")
        low = self.register(self.reply("yd", "2", min_quantity="100"))
        for name, rate in (("worksheet_yards_per_metre","1.0936"), ("budget_yards_per_metre","1.1")):
            fields = self.quote_fields(self.csrf, self.rfq, low)
            response = self.post(self.client, self.url, dict(fields, quantity_1=self.qty, **{name:rate}))
            self.assertContains(response, "低于供应商最低", status_code=400)

    def convert(self, source, target, count, price, status=200, **values):
        fields = dict(action="convert_units", from_unit=source, to_unit=target, amount=str(count), price=str(price),
                      csrfmiddlewaretoken=self.csrf)
        page = self.post(self.client, self.url, dict(fields, **values))
        self.assertEqual(page.status_code, status)
        if status == 200:
            self.assertContains(page, "折合")
            return page.context["conversion"].result

    def test_quantity_and_price_reciprocals_and_no_records(self):
        self.source()
        for unit, other, count, price, out, converted, fields in (
                ("kg","yd",10,"88.5",295,3,self.proof), ("m","yd","91.44",2,100,"1.8288",{}),
                ("m","yd",100,"1.0936","109.36",1,dict(yard_factor="1.0936")),
                ("m","yd",100,"1.1",110,1,dict(yard_factor="1.1")),
                ("m","yd",100,"1.234", "123.4",1,dict(yard_factor="1.234"))):
            for a,b,x,y,u,v in ((unit,other,count,price,out,converted), (other,unit,out,converted,count,price)):
                result = self.convert(a,b,x,y,**fields)
                self.assertEqual((D(result["amount"]),D(result["price"])),(D(u),D(v)))
        self.convert("kg","yd",10,96,400)
        self.convert("m","yd",100,1,400,yard_factor="1.09")
        self.convert("m","kg",100,1,400,yard_factor="1.1",**self.proof)
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        self.assertFalse(OwnerSupplierReply.objects.exists())

    def test_boxes_and_two_container_types_only_declared_capacities(self):
        self.source()
        packing = dict(rolls_per_box=60, boxes_20gp=400, boxes_40hq=950, packing_source="Verified loading sheet",
                       packing_confirmed="yes", packing_date=self.day)
        for unit, boxes in (("20GP",400),("40HQ",950)):
            totals = {"roll":boxes*60, "box":boxes, unit:1}
            for source in totals:
                for target in totals:
                    if source == target:
                        continue
                    result = self.convert(source,target,totals[source],boxes*60//totals[source],**packing)
                    self.assertEqual(D(result["amount"]), totals[target])
                    self.assertEqual(D(result["price"]), boxes*60//totals[target])
        self.assertEqual(self.convert("roll","box",30,3,**packing)["amount"],"0.5")
        for edits in (dict(boxes_40hq=""),dict(boxes_40hq="1.1"),dict(rolls_per_box=0),
                      dict(packing_confirmed=""),dict(packing_source=""),dict(packing_date="2099-01-01")):
            self.convert("40HQ","roll",1,1,400,**dict(packing,**edits))
        self.convert("kg","roll",1,1,400,**packing)
        self.convert("20GP","roll",1,1,400,**dict(packing,boxes_20gp=""))
        self.assertFalse(OwnerSupplierReply.objects.exists())
        peer, _ = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(self.url).status_code, 404)
        self.assertEqual(self.client.post(self.url, dict(action="convert_units")).status_code, 403)
