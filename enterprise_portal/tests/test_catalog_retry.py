"""Synthetic multipart replay for the local photo retry and catalog outcome."""
from base64 import b64decode
from io import BytesIO
from zipfile import ZipFile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image, ImageChops

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase


class CatalogRetryTests(EmailVerifiedTestCase):
    colors = [(208, 24, 24), (24, 208, 24), (24, 24, 208)]

    def setUp(self):
        super().setUp()
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(User.objects.create_superuser("relay16", email="r16@example.test"))
        self.url = reverse("enterprise-catalog-images")
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.data = dict(csrfmiddlewaretoken=self.client.cookies["csrftoken"].value, format="png",
                         edge=0, sharpness=100, brightness=100, color=100, sheet="on", columns=3,
                         title="private title", caption=["left", "SKU-02", "right"])
        self.originals = []
        for color in self.colors:
            stream = BytesIO()
            Image.new("RGB", (480, 320), color).save(stream, "PNG")
            self.originals.append(stream.getvalue())

    def post(self, action, broken=False, **options):
        images = [SimpleUploadedFile("private.png", raw, "image/png") for raw in self.originals]
        if broken:
            images[1] = SimpleUploadedFile("SKU-02.png", self.originals[1][:64], "image/png")
        return self.client.post(self.url, dict(self.data, action=action, images=images, **options))

    def archive(self, **options):
        reply = self.post("export", **options)
        self.assertEqual(reply.status_code, 200)
        self.assertIn("no-store", reply["Cache-Control"])
        with ZipFile(BytesIO(reply.content)) as archive:
            return {n: archive.read(n) for n in archive.namelist()}

    def test_retry_preserves_slot_caption_and_neighbors(self):
        p = self.post("preview", broken=True).json()
        self.assertEqual(["error" in row for row in p["rows"]], [False, True, False])
        self.assertFalse(p["ok"])
        self.assertNotIn("sheet", p)
        self.assertEqual(self.post("export", broken=True).status_code, 400)
        p = self.post("preview").json()
        self.assertTrue(p["ok"])
        self.assertIn("sheet", p)
        archive = self.archive()
        self.assertEqual(list(archive), ["001-private.png", "002-private.png", "003-private.png", "catalog.jpg"])
        for i, color in enumerate(self.colors, 1):
            with Image.open(BytesIO(archive[f"{i:03}-private.png"])) as photo:
                self.assertEqual(photo.size, (480, 320))
                self.assertEqual(photo.getextrema(), tuple((c, c) for c in color))
        other = self.archive(caption=["left", "altered", "right"])
        with Image.open(BytesIO(archive["catalog.jpg"])) as sheet, Image.open(BytesIO(other["catalog.jpg"])) as changed:
            self.assertEqual(sheet.size, (1440, 480))
            for i in range(3):
                pixel = sheet.getpixel((240 + 480 * i, 230))
                self.assertEqual(pixel.index(max(pixel)), i)
            box = ImageChops.difference(sheet, changed).getbbox()
            self.assertIsNotNone(box)
            self.assertTrue(480 <= box[0] < box[2] <= 960 and 380 <= box[1] < box[3] <= 470, box)

    def test_supplier_preview_and_copy_identify_one_recipient(self):
        def outputs(preview, archive):
            return [row["src"] for row in preview["rows"]] + [preview["sheet"], *archive.values()]

        variants = [outputs(self.post("preview").json(), self.archive())]
        for purpose in ("quote", "sample"):
            for action in ("preview", "export"):
                reply = self.post(action, purpose=purpose, recipient="  ")
                self.assertEqual(reply.status_code, 400)
                self.assertNotIn("Content-Disposition", reply)
            for recipient in ("Factory-A", "Factory-B"):
                preview = self.post("preview", purpose=purpose, recipient=recipient).json()
                self.assertTrue(preview["ok"])
                archive = self.archive(purpose=purpose, recipient=recipient)
                names = ["001-sample.png", "002-sample.png", "003-sample.png"]
                self.assertEqual([row["output"] for row in preview["rows"]], names)
                self.assertEqual(list(archive), names + ["catalog.jpg"])
                variants.append(outputs(preview, archive))
        # Each image and sheet must change with recipient or purpose in both outputs.
        for members in zip(*variants, strict=True):
            self.assertEqual(len(set(members)), len(variants))
        page = self.client.get(self.url).content.decode()
        before, _ = page.split('id="preview"')
        for text in ("通用版（无水印）", "供应商询价", "供应商打样", 'name="recipient"', "水印不能代替外发授权"):
            self.assertIn(text, before)

    def test_exclusive_copy_cannot_reveal_old_captions(self):
        mark = dict(purpose="exclusive", recipient="Test-1")
        self.assertFalse(self.post("preview", broken=True, **mark).json()["ok"])
        self.assertEqual(self.post("export", broken=True, **mark).status_code, 400)
        self.assertTrue(self.post("preview", **mark).json()["ok"])
        marked = self.archive(**mark)
        self.assertEqual(list(marked), ["001-sample.png", "002-sample.png", "003-sample.png", "catalog.jpg"])
        self.assertEqual(marked, self.archive(**mark, title="other", caption=["none"] * 3))
        other = self.archive(purpose="exclusive", recipient="Test-2")
        for n in marked:
            self.assertNotEqual(marked[n], other[n], n)

    def test_book_recovered_photos_keep_codes_and_prices(self):
        data = dict(book="en", book_currency="USD", book_code=["P1", "P2", "P3"],
                    book_product=["red", "green", "blue"], book_spec=["20 mm"] * 3,
                    book_minimum=["10"] * 3, book_unit=["pc"] * 3, book_price=["11", "22", "33"])
        self.assertEqual(self.post("export", broken=True, **data).status_code, 400)
        self.assertTrue(self.post("preview", **data).json()["ok"])
        archive = self.archive(**data)
        self.assertEqual(list(archive), ["catalog.html"])
        html = archive["catalog.html"].decode()
        for internal in ("private", "SKU-02"):
            self.assertNotIn(internal, html)
        cards = html.split("<article>")[1:]
        self.assertEqual(len(cards), 3)
        for i, card in enumerate(cards):
            self.assertIn(f'<img alt="P{i + 1}"', card)
            self.assertIn(f'USD {11 * (i + 1)} / pc', card)
            with Image.open(BytesIO(b64decode(card.split("base64,")[1].split('"')[0]))) as photo:
                pixel = photo.getpixel((120, 120))
                self.assertEqual(pixel.index(max(pixel)), i)
