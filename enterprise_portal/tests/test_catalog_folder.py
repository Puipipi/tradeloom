"""Exercise the verified owner endpoint with a synthetic mixed folder."""
import base64
import re
import tempfile
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase


def encoded(image, fmt="PNG", **options):
    data = BytesIO()
    image.save(data, fmt, **options)
    return data.getvalue()


class CatalogFolderTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(User.objects.create_superuser("folder", email="folder@example.test"))
        self.url = reverse("enterprise-catalog-images")
        page = self.client.get(self.url)
        self.assertContains(page, 'multiple webkitdirectory')
        self.assertContains(page, '一键增强并预览')
        self.opts = dict(csrfmiddlewaretoken=self.client.cookies["csrftoken"].value, format="png",
                         edge=0, sharpness=150, brightness=110, color=110, sheet="on", columns=2)
        edge = Image.new("RGB", (64, 48), (80, 100, 120))
        edge.paste((140, 100, 120), (32, 0, 64, 48))
        green = Image.new("RGBA", edge.size, (20, 160, 10, 255))
        green.paste((0, 0, 0, 0), (0, 0, 24, 48))
        self.photos = [
            ("same.png", encoded(edge)),
            ("same.png", encoded(green)),
            ("three.tif", encoded(Image.new("RGB", edge.size, (30, 30, 180)), "TIFF")),
            ("four.JPG", encoded(Image.new("RGB", edge.size, (200, 50, 10)), "JPEG")),
        ]

    def request_batch(self, photos, action="preview", **changes):
        images = [SimpleUploadedFile(name, data) for name, data in photos]
        return self.client.post(self.url, {**self.opts, "action": action, "images": images, **changes})

    def test_mixed_folder_never_exports_partial_or_silent_first_frames(self):
        a, b = (Image.new("RGB", (16, 16), c) for c in ("blue", "red"))
        mixed = [self.photos[0], ("bad.jpg", b"invalid"), self.photos[1]]
        for fmt in ("TIFF", "PNG"):
            mixed.append(("multi." + fmt.lower(), encoded(a, fmt, save_all=True, append_images=[b])))
        mixed.extend(self.photos[2:])
        preview = self.request_batch(mixed).json()
        self.assertFalse(preview["ok"])
        self.assertNotIn("sheet", preview)
        self.assertEqual([i for i, r in enumerate(preview["rows"]) if "error" in r], [1, 3, 4])
        for i in (3, 4):
            self.assertIn("多页或动画", preview["rows"][i]["error"])
        blocked = self.request_batch(mixed, "export")
        self.assertEqual(blocked.status_code, 400)
        self.assertNotIn("Content-Disposition", blocked)
        kept = [p for p, row in zip(mixed, preview["rows"]) if "error" not in row]
        self.assertEqual(kept, self.photos)
        self.assertTrue(self.request_batch(kept).json()["ok"])
        self.assertEqual(self.request_batch(kept, "export").status_code, 200)

    def test_three_conversions_enhance_every_tile_and_keep_names_distinct(self):
        for suffix, codec in [("png", "PNG"), ("tiff", "TIFF"), ("jpg", "JPEG")]:
            labels = ["A · 3/8 inch", "B", "C", "D"]
            preview = self.request_batch(self.photos, format=suffix, caption=labels).json()
            self.assertTrue(preview["ok"])
            self.assertTrue(preview["sheet"].startswith("data:image/jpeg;base64,"))
            names = [f"{i:03}-{stem}.{suffix}" for i, stem in enumerate(("same", "same", "three", "four"), 1)]
            self.assertEqual([r["output"] for r in preview["rows"]], names)
            response = self.request_batch(self.photos, "export", format=suffix, caption=labels)
            with ZipFile(BytesIO(response.content)) as archive:
                self.assertEqual(archive.namelist(), names + ["catalog.jpg"])
                self.assertIsNone(archive.testzip())
                with Image.open(BytesIO(archive.read("catalog.jpg"))) as sheet:
                    self.assertEqual(sheet.size, (960, 860))
                    for i, name in enumerate(names):
                        with Image.open(BytesIO(archive.read(name))) as image:
                            self.assertEqual(image.format, codec)
                            px = image.getpixel((45, 24))
                            if i == 0:
                                self.assertGreater(px[0], 150)
                                self.assertLess(px[1], 111)
                                if suffix != "jpg":
                                    contrast = image.getpixel((32, 24))[0] - image.getpixel((31, 24))[0]
                                    self.assertGreater(contrast, 73)
                            else:
                                self.assertGreater(px[{1: 1, 2: 2, 3: 0}[i]], [0, 172, 198, 220][i])
                            if i == 1:
                                corner = image.getpixel((4, 4))
                                if suffix == "jpg":
                                    self.assertGreater(min(corner), 246)
                                else:
                                    self.assertEqual(corner[-1], 0)
                            x, y = 480 * (i % 2), 380 * (i // 2)
                            tile = sheet.getpixel((x + 253, y + 240))
                            self.assertLess(max(abs(a - b) for a, b in zip(tile, px)), 12)
                            self.assertLess(sheet.crop((x+24, y+402, x+200, y+450)).getextrema()[0][0], 130)

    def test_duplicate_basenames_match_prices_and_pixels_in_customer_book(self):
        options = dict(book="en", book_currency="USD", book_code=["A01", "B02"],
                       book_product=["Ribbon", "Bow"], book_spec=["12 mm", "25 mm"],
                       book_minimum=["30", "60"], book_unit=["roll", "box"], book_price=["2.35", "3.55"])
        photos = self.photos[:2]
        rows = self.request_batch(photos, **options).json()["rows"]
        self.assertIn("USD 2.35 / roll", rows[0]["summary"])
        self.assertIn("USD 3.55 / box", rows[1]["summary"])
        result = self.request_batch(photos, "export", **options)
        with ZipFile(BytesIO(result.content)) as archive:
            self.assertEqual(archive.namelist(), ["catalog.html"])
            html = archive.read("catalog.html").decode()
        self.assertNotIn("same.png", html)
        self.assertLess(html.index("A01"), html.index("USD 2.35 / roll"))
        self.assertLess(html.index("USD 2.35 / roll"), html.index("B02"))
        self.assertLess(html.index("B02"), html.index("USD 3.55 / box"))
        data = re.findall('base64,([^"]+)"', html)
        self.assertEqual(len(data), 2)
        for index, text in enumerate(data):
            with Image.open(BytesIO(base64.b64decode(text))) as image:
                red, green, _ = image.getpixel((45, 24))
                self.assertEqual(red > green, index == 0)

    def test_complete_24_file_limit(self):
        photos = self.photos * 6
        result = self.request_batch(photos, "export", sheet="")
        with ZipFile(BytesIO(result.content)) as archive:
            self.assertEqual(len(set(archive.namelist())), 24)
            self.assertIsNone(archive.testzip())
        self.assertEqual(self.request_batch(photos + photos[:1], "export").status_code, 400)

    def test_nested_folder_same_region_and_unchanged_originals(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            paths = []
            for i, (name, data) in enumerate(self.photos):
                target = root / str(i) / name
                target.parent.mkdir()
                target.write_bytes(data)
                paths.append(target)
            files = sorted(p for p in root.rglob("*") if p.is_file())
            self.assertEqual(files, paths)
            samples = {}
            for label, sharp, bright, color in [("neutral", 100, 100, 100), ("sharp", 150, 100, 100),
                                                 ("bright", 100, 110, 100), ("color", 100, 100, 110),
                                                 ("preset", 150, 110, 110)]:
                response = self.request_batch([(f.name, f.read_bytes()) for f in files], "export",
                                              sharpness=sharp, brightness=bright, color=color)
                target = root / (label + ".zip")
                target.write_bytes(response.content)
                with ZipFile(target) as archive:
                    self.assertEqual(len(archive.namelist()), 5)
                    with Image.open(BytesIO(archive.read("001-same.png"))) as img:
                        flat, left, right = [img.getpixel((x, 24)) for x in (8, 31, 32)]
                        samples[label] = (flat, right[0] - left[0])
            self.assertEqual(samples["neutral"], ((80, 100, 120), 60))
            self.assertEqual(samples["bright"][0], (88, 110, 132))
            self.assertGreater(samples["sharp"][1], 60)
            self.assertGreater(samples["color"][0][2] - samples["color"][0][0], 40)
            self.assertGreater(samples["preset"][1], samples["sharp"][1])
            self.assertEqual([(f.name, f.read_bytes()) for f in paths], self.photos)
