import base64
import re
from io import BytesIO
from zipfile import ZipFile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image, PngImagePlugin

from enterprise_portal.testing import EmailVerifiedTestCase


class CatalogBookDeliveryTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.create_superuser("catalog-review", email="review@example.test"))
        self.url = reverse("enterprise-catalog-images")

    def batch(self, **changes):
        photos = []
        info = PngImagePlugin.PngInfo()
        info.add_text("Comment", "PRIVATE-EXIF")
        for i in range(6):
            buf = BytesIO()
            Image.new("RGB", (840, 540), (30*i, 60, 120)).save(buf, "PNG", pnginfo=info)
            photos.append(SimpleUploadedFile(f"PRIVATE-{i}.png", buf.getvalue()))
        return {
            "action": "export", "book": "zh", "book_currency": "EUR", "title": "PRIVATE-INTERNAL",
            "format": "jpg", "edge": "2000", "brightness": 100, "color": 100, "sharpness": 100,
            "columns": 3, "images": photos, "caption": ["PRIVATE-CAPTION"] * 6,
            "book_code": [f"SKU-{i}" + "款" * 115 for i in range(6)],
            "book_product": ["新品" * 147 + "Ribbon"] * 6, "book_spec": ["材质" * 213 + "SPEC"] * 6,
            "book_minimum": ["400"] * 6, "book_unit": ["box", "roll"] * 3,
            "book_price": [f"{i+1}.125" for i in range(6)], **changes,
        }

    def test_print_cards_carry_only_the_matching_public_fields_and_photo(self):
        for currency in ("EUR", ""):
            plan = self.batch(book_currency=currency)
            response = self.client.post(self.url, plan)
            self.assertEqual(response.status_code, 200)
            with ZipFile(BytesIO(response.content)) as archive:
                self.assertEqual(archive.namelist(), ["catalog.html"])
                page = archive.read("catalog.html").decode()
            self.assertNotIn("PRIVATE-", page)
            self.assertIn("size:A4", page)
            cards = re.findall(r"<article>(.*?)</article>", page, re.S)
            self.assertEqual(len(cards), 6)
            for i, card in enumerate(cards):
                unit = plan["book_unit"][i]
                self.assertIn(plan["book_code"][i], card)
                self.assertIn(plan["book_product"][i], card)
                self.assertIn(plan["book_spec"][i], card)
                self.assertIn(f"起订量 400 {unit}", card)
                if currency:
                    self.assertIn(f"EUR {i+1}.125 / {unit}", card)
                else:
                    self.assertNotIn(".125", card)
                raw = base64.b64decode(card.split("base64,")[1].split('"')[0])
                self.assertNotIn(b"PRIVATE-", raw)
                with Image.open(BytesIO(raw)) as image:
                    self.assertAlmostEqual(image.getpixel((10, 10))[0], i * 30, delta=3)

    def test_missing_one_unit_or_price_rejects_the_entire_quote(self):
        for change in ({"book_unit": ["box"] * 5 + [" "]}, {"book_price": ["1.50"] * 5 + [""]},
                       {"book_price": ["2.50"] * 5}):
            self.assertEqual(self.client.post(self.url, self.batch(**change)).status_code, 400)
