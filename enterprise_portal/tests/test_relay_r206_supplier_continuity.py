"""Owner-assisted RFQ, confirmed quote tiers and signed purchase copy boundaries."""
from decimal import Decimal
from html.parser import HTMLParser
from io import BytesIO
from uuid import uuid4

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import load_workbook

from enterprise_portal.models import BusinessQuoteDraft, PurchaseDraft, PurchaseReceipt, PurchaseReturn, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.tests.test_intake_parser import _synthetic_png
from . import test_trade_handoff as flow


class Choices(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.options, self.inputs, self.active = {}, {}, None
        self.quote_units = []
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        if tag == "input":
            self.inputs[dict(attrs).get("name")] = dict(attrs).get("value")
            if dict(attrs).get("name") == "quote_unit" and dict(attrs).get("type") == "radio":
                self.quote_units.append(dict(attrs))
        elif tag == "select":
            self.active = dict(attrs).get("name")
            self.options[self.active] = []
        elif tag == "option" and self.active:
            self.options[self.active].append(dict(attrs).get("value"))

    def handle_endtag(self, tag):
        if tag == "select":
            self.active = None


class AssistedPurchaseTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    post = staticmethod(flow.TradeHandoffTests.post)
    reply_fields = flow.TradeHandoffTests.reply_fields
    add_reply = flow.TradeHandoffTests.add_reply
    quote_fields = flow.TradeHandoffTests.quote_fields
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.new = reverse("enterprise-owner-quote-sourcing")

    def inquire(self, unit="m"):
        fields = dict(csrfmiddlewaretoken=self.csrf, action="create_sourcing", request_key=uuid4().hex,
                      customer_label="模拟客户", item_label="织带", quote_unit=unit, specification="38mm 酒红",
                      mode="stock", quantity_1="91.44" if unit == "m" else "100", quantity_2="200",
                      quantity_3="", quantity_4="", quantity_5="")
        response = self.post(self.client, self.new, fields)
        self.assertEqual(response.status_code, 302)
        self.url = response.url
        page = self.client.get(self.url)
        self.sourcing = page.context["selected"]
        self.assertEqual(self.sourcing.requirements["quote_unit"], unit)
        return Choices(page).options

    def quote(self):
        self.inquire()
        yard = self.add_reply(self.client, self.csrf, self.sourcing, sample_status="passed", delivery_status="possible")
        metre = self.add_reply(self.client, self.csrf, self.sourcing, quantity="200", unit="m", unit_price="1.75",
                               supplier="模拟乙", reference="Q-SECOND", sample_status="passed", delivery_status="possible")
        fields = dict(self.quote_fields(self.csrf, self.sourcing, yard), quantity_2="200", margin_2="35",
                      reply_2=str(metre.pk))
        return yard, metre, fields

    def test_rendered_units_and_compatible_supplier_choices(self):
        page = self.client.get(self.new)
        units = Choices(page).quote_units
        self.assertEqual([item["value"] for item in units], ["m", "yd", "kg", "pc"])
        self.assertTrue(all("required" in item and "checked" not in item for item in units))
        self.assertContains(page, "<legend>报价单位</legend>")
        for name in ("米 (m)", "码 (yd)", "公斤 (kg)", "件 (pc)"):
            self.assertContains(page, name)
        for unit, expected in (("m", ["m", "yd", "kg"]), ("yd", ["yd", "m", "kg"]),
                               ("kg", ["kg", "yd", "m"]), ("pc", ["pc"])):
            self.assertEqual(self.inquire(unit)["unit"], expected)
        invalid = self.reply_fields(self.csrf, self.sourcing, quantity="100", unit="m")
        self.assertEqual(self.post(self.client, self.url, invalid).status_code, 400)
        self.assertFalse(self.sourcing.replies.exists())

    def test_reordered_or_gapped_tiers_cannot_reassign_the_confirmed_margins(self):
        yard, metre, fields = self.quote()
        reversed_rows = dict(fields, quantity_1="200", reply_1=str(metre.pk), margin_1="35",
                             quantity_2="91.44", reply_2=str(yard.pk), margin_2="20")
        gapped = dict(fields, quantity_2="", reply_2="", margin_2="61", quantity_3="200",
                      reply_3=str(metre.pk), margin_3="35")
        for payload in (reversed_rows, gapped):
            with self.subTest(first=payload["quantity_1"]):
                result = self.post(self.client, self.url, dict(payload, request_key=uuid4().hex))
                self.assertEqual(result.status_code, 400)
                self.assertFalse(BusinessQuoteDraft.objects.exists())

    def test_yard_price_and_confirmed_copy_stay_with_the_original_owner_and_revision(self):
        yard, metre, fields = self.quote()
        other, _ = self.verified_client(self.other_owner)
        self.assertEqual(other.get(self.url + "?history=1").status_code, 404)
        options = Choices(self.client.get(self.url)).options
        self.assertEqual(options["reply_1"], ["", str(yard.pk)])
        self.assertEqual(options["reply_2"], ["", str(metre.pk)])
        history = self.client.get(self.url + "?history=1").context["groups"]
        self.assertEqual([(row["quantity"], row["offered"][0]["terms"]["unit"]) for row in history],
                         [("91.44", "yd"), ("200", "m")])
        result = self.post(self.client, self.url, fields)
        self.assertEqual(result.status_code, 302)
        self.assertEqual(Choices(self.client.get(result.url)).inputs["quote_unit"], "m")
        draft = BusinessQuoteDraft.objects.get(owner=self.owner)
        rev = draft.revisions.get(revision=1)
        snap = rev.snapshot
        self.assertEqual(snap["quote_unit"], "m")
        self.assertEqual(snap["supplier_basis"]["sourcing_id"], str(self.sourcing.pk))
        self.assertEqual([r["reply_id"] for r in snap["supplier_basis"]["tiers"]], [str(yard.pk), str(metre.pk)])
        self.assertEqual([r["terms"] for r in snap["supplier_basis"]["tiers"]], [yard.terms, metre.terms])
        self.assertEqual([(r["quantity"], r["target_margin_percent"]) for r in snap["calculation"]["tiers"]],
                         [("91.44", "20"), ("200", "35")])
        link = f"{self.ops}?new=1&quote={draft.pk}&version=1&tier=1"
        self.assertEqual(other.get(link).status_code, 404)
        response = self.client.post(link, dict(number="FLOW", due=flow.day(14), confirm_quote="on",
                                               csrfmiddlewaretoken=self.csrf))
        self.assertEqual(response.status_code, 302)
        self.order = TradeOrder.objects.get(owner=self.owner, quote_revision=rev, quote_tier=1)

        def seed(tab):
            return self.client.get(self.step_url(tab)).context["form"].initial.copy()

        design = seed("design")
        self.assertNotIn("qty", design)
        self.step("design", item="A", request="卷带", color="红", qty=100, per_box=25, sample="样", **design)
        contract = seed("contract")
        self.assertEqual(Decimal(contract["amount"]), Decimal("294.4368"))
        self.step("contract", contract="C", deposit=0, balance_date=flow.day(15), terms="模拟", **contract)
        material = seed("material")
        self.assertEqual([material[k] for k in ("vendor", "unit", "usage", "unit_price")],
                         [yard.terms["supplier"], "码", "1", "2"])
        line = self.step("material", material="M", category="标准件", spare=0, purchase="PO", arrival=flow.day(),
                         sequence=1, checks="样板", **material)
        url = reverse("enterprise-deadlines")
        when = flow.day(-1)
        create = f"{url}?order={self.order.pk}&line={line.pk}"
        self.assertEqual(self.client.post(create, dict(action="save", sent=when, confirmed=when, contact="模拟",
                         workdays=1, csrfmiddlewaretoken=self.csrf)).status_code, 302)
        entry = PurchaseReturn.objects.get(order=self.order)
        edit = f"{url}?contract={entry.pk}"
        copy = dict(action="archive", revision=self.order.revision, buyer="模拟买方", supplier=entry.vendor,
                    dated=when, edition="V1", reason="核对", payment="模拟", quality="模拟", secret="模拟",
                    breach="模拟", confirmed="on", csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(edit + "&draft=1", copy).status_code, 302)
        archived = PurchaseDraft.objects.get(order=self.order)
        book = load_workbook(BytesIO(bytes(archived.content)))
        self.addCleanup(book.close)
        row = book.active[6]
        self.assertEqual(row[3].value, "码")
        self.assertEqual([Decimal(cell.value) for cell in row[4:9]], [100, 100, 100, 2, 200])
        raw = _synthetic_png()
        data = dict(action="file", revision=entry.revision, draft=archived.pk, verified="on",
                    received=f"{when}T12:00", attachment=SimpleUploadedFile("signed.png", raw),
                    csrfmiddlewaretoken=self.csrf)
        self.assertEqual(self.client.post(edit, data).status_code, 302)
        receipt = PurchaseReceipt.objects.get(record=entry)
        self.assertEqual((receipt.draft_id, bytes(receipt.content)), (archived.pk, raw))
        self.assertEqual(other.get(f"{url}?copy={archived.pk}").status_code, 404)
        self.assertEqual(other.get(f"{url}?file={entry.pk}").status_code, 404)
        rev.refresh_from_db()
        self.assertEqual(rev.snapshot, snap)
