from io import BytesIO
from zipfile import ZipFile

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import reverse
from PIL import Image

from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase


def photo(fmt="PNG", size=(64, 48), **kwargs):
    stream = BytesIO()
    Image.new("RGB", size, (80, 100, 120)).save(stream, fmt, **kwargs)
    return SimpleUploadedFile("样品." + fmt.lower(), stream.getvalue())


class CatalogImageTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("photos", email="photos@example.test")
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-catalog-images")
        page = self.client.get(self.url)
        self.assertContains(page, reverse("enterprise-workbench-products"))
        self.options = dict(csrfmiddlewaretoken=self.client.cookies["csrftoken"].value,
                            action="preview", format="png", edge=1200, sharpness=100,
                            brightness=150, color=100, sheet="on", title="客户选样", columns=2)

    def book_data(self, **kwargs):
        return {**self.options, "book": "en", "images": photo(size=(2400,1200)), "caption": "内部成本",
                "book_code": "A-1", "book_product": "Ribbon<script>", "book_spec": "25 mm",
                "book_minimum": "30", "book_unit": "roll", "book_price":"29.854", **kwargs}

    def test_book_sku_scope_and_current_price(self):
        from datetime import timedelta
        from unittest.mock import patch
        from django.utils import timezone
        from workbench.models import OwnerSku, OwnerSkuCostEntry
        now = timezone.now()
        other = User.objects.create_user("elsewhere")
        for code in ("A", "B", "C", "D", "E", "F", "G", "H"):
            sku = OwnerSku.objects.create(owner=other if code=="C" else self.owner, active=code!="D",
                sku=code, name="Ribbon", material="Silk", series="Easter", size="125mm" if code=="E" else "25mm")
            for n in (1, 2):
                stamp = now - timedelta(seconds=0 if code=="H" else 3-n)
                with patch("django.utils.timezone.now", return_value=stamp):
                    OwnerSkuCostEntry.objects.create(sku=sku, price=4 if code=="B" and n==2 else 3,
                        cost_cny=106, price_currency="CNY" if code=="F" else "USD", request_key=str(n),
                        payload_digest="a"*64)
            if code=="G":
                OwnerSkuCostEntry.objects.create(sku=sku, request_key="3", payload_digest="b"*64, cost_cny=50)
        query = dict(self.options, action="find_skus", term="east", material="sil", size="25mm",
                     currency="USD", floor="3", ceiling="3")
        data = self.client.post(self.url, query).json()
        self.assertEqual(data, {"matches":[dict(sku="A",name="Ribbon",material="Silk",size="25mm")],"more":False})
        for args in (dict(floor="4"),dict(currency=""),dict(ceiling="NaN")):
            self.assertEqual(self.client.post(self.url, dict(query, **args)).status_code,400)

    def test_standalone_catalog_privacy_and_print(self):
        preview = self.client.post(self.url, self.book_data()).json()
        self.assertNotIn("sheet", preview)
        self.assertIn("MOQ 30 roll", preview["rows"][0]["summary"])
        result = self.client.post(self.url, self.book_data(action="export"))
        with ZipFile(BytesIO(result.content)) as archive:
            self.assertEqual(archive.namelist(), ["catalog.html"])
            html = archive.read("catalog.html").decode()
        for text in ("样品", "内部成本", "29.854", "<script>", "客户选样", "http:"):
            self.assertNotIn(text, html)
        for text in ("A-1", "Ribbon&lt;script&gt;", "25 mm", "MOQ 30 roll", "break-inside:avoid"):
            self.assertIn(text, html)
        import base64
        content = base64.b64decode(html.split("base64,")[1].split('"')[0])
        with Image.open(BytesIO(content)) as output:
            self.assertEqual(output.size, (2000, 1000))
        result = self.client.post(self.url, self.book_data(action="export", book="zh", book_currency="EUR"))
        with ZipFile(BytesIO(result.content)) as archive:
            html = archive.read("catalog.html").decode()
        self.assertIn("起订量 30 roll", html)
        self.assertIn("EUR 29.854 / roll", html)

    def test_book_reject_invalid_and_partial(self):
        for values in (dict(book_minimum="0"), dict(book_currency="GBP",book_price="-4"),
                       dict(book_spec=" "),dict(book="other"),dict(images=[photo(),photo()])):
            self.assertEqual(self.client.post(self.url, self.book_data(action="export", **values)).status_code, 400)

    def test_tool_is_in_product_actions(self):
        page = self.client.get(reverse("enterprise-workbench-products"))
        self.assertContains(page, self.url)
        self.assertContains(page, "批量处理产品图", count=1)
        self.assertContains(page, "查看批次商品")

    def test_material_preview_is_local_and_separate_from_batch_upload(self):
        page = self.client.get(self.url)
        self.assertContains(page, "换材质预览")
        self.assertContains(page, "保存模拟图 PNG")
        self.assertContains(page, "material-preview.js")
        self.assertContains(page, "material-surface.js")
        html = page.content.decode()
        before, form = html.split('<form method="post"')
        for slot in ("fabric-base", "fabric-swatch"):
            self.assertIn(f'id="{slot}"', before)
            self.assertNotIn(slot, form)

    def test_owner_scope_csrf_and_conflict(self):
        self.assertEqual(self.client.post(self.url, {"images": photo()}).status_code, 403)
        self.assertEqual(self.client.post(self.url, dict(self.options, images=photo()),
                                         HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertIn(unverified.get(self.url).status_code, (302, 403))
        self.owner.groups.add(Group.objects.get_or_create(name="工厂登记员")[0])
        self.assertEqual(self.client.post(self.url, dict(self.options, images=photo())).status_code, 403)
        other = User.objects.create_user("not-owner", email="reader@example.test")
        self.client.force_login(other)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, dict(self.options, images=photo(),
                         csrfmiddlewaretoken=self.client.cookies["csrftoken"].value)).status_code, 403)

    def test_preview_then_export_duplicate_stems_and_caption_sheet(self):
        def images():
            return [photo("TIFF"), photo("JPEG"), photo("PNG", size=(2400, 1200))]

        args = dict(self.options, caption=["甲", "乙", "丙"])
        preview = self.client.post(self.url, dict(args, images=images())).json()
        self.assertTrue(preview["ok"])
        self.assertEqual(preview["rows"][-1]["width"], 1200)
        self.assertTrue(preview["sheet"].startswith("data:image/jpeg;base64,"))
        response = self.client.post(self.url, dict(args, action="export", images=images()))
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertIn("no-store", response["Cache-Control"])
        with ZipFile(BytesIO(response.content)) as package:
            self.assertEqual(package.namelist(), ["001-样品.png", "002-样品.png", "003-样品.png", "catalog.jpg"])
            with Image.open(package.open("001-样品.png")) as converted:
                self.assertEqual(converted.getpixel((0, 0)), (120, 150, 180))
            with Image.open(package.open("catalog.jpg")) as sheet:
                self.assertEqual(sheet.size, (960, 860))
                self.assertLess(sheet.crop((24, 400, 410, 440)).convert("L").getextrema()[0], 150)

    def test_sheet_preserves_fraction_and_price_punctuation_without_changing_filenames(self):
        from unittest.mock import patch
        from enterprise_portal import catalog_images

        for action in ("preview", "export"):
            source = photo()
            source.name = "样品:蓝.png"
            args = dict(self.options, action=action, title="规格 A/B: 蓝", images=[source],
                        caption=['3/8" · USD 2.50 / roll'])
            with patch.object(catalog_images, "caption", wraps=catalog_images.caption) as draw:
                response = self.client.post(self.url, args)
            self.assertEqual(response.status_code, 200)
            self.assertEqual([call.args[3] for call in draw.call_args_list],
                             ["规格 A/B: 蓝", '001   3/8" · USD 2.50 / roll'])
            if action == "preview":
                self.assertEqual(response.json()["rows"][0]["output"], "001-样品_蓝.png")
            else:
                with ZipFile(BytesIO(response.content)) as package:
                    self.assertEqual(package.namelist(), ["001-样品_蓝.png", "catalog.jpg"])

    def test_recipient_copy_no_originals(self):
        import base64
        from PIL import ImageChops
        images = []
        for who in ("甲厂-001", "乙厂-002"):
            data = dict(self.options, action="export", purpose="exclusive", recipient=who,
                        caption="内部编号", brightness=100, images=photo(size=(640,480)))
            response = self.client.post(self.url, data)
            self.assertEqual(response.status_code, 200)
            with ZipFile(BytesIO(response.content)) as z:
                self.assertEqual(z.namelist(), ["001-sample.png","catalog.jpg"])
                images.append(Image.open(z.open("001-sample.png")).copy())
                sheet = Image.open(z.open("catalog.jpg"))
                self.assertGreater(sheet.crop((100,160,350,300)).getextrema()[0][1],120)
        for y in (80,240,400):
            self.assertIsNotNone(ImageChops.difference(*images).crop((0,y-60,640,y+60)).getbbox())
        marked = self.client.post(self.url, self.book_data(action="export", recipient="甲厂", purpose="quote"))
        with ZipFile(BytesIO(marked.content)) as z:
            content = z.read("catalog.html").decode().split("base64,")[1].split('"')[0]
            self.assertGreater(Image.open(BytesIO(base64.b64decode(content))).getextrema()[0][1],150)

    def test_reject_ambiguous_watermark_before_processing(self):
        for action in ("preview", "export"):
            for purpose, recipient in (("exclusive", ["Buyer-A", "Buyer-B"]),
                                       (["exclusive", "sample"], "Buyer-A"),
                                       (["exclusive", ""], ["Buyer-A", ""])):
                with self.subTest(action=action, purpose=purpose, recipient=recipient):
                    response = self.client.post(self.url, dict(self.options, action=action,
                        images=photo(size=(640, 480)), purpose=purpose, recipient=recipient))
                    self.assertEqual(response.status_code, 400)
                    self.assertNotIn("Content-Disposition", response)
                    warning = "每批只能指定一个收件单位和一种水印用途"
                    if action == "preview":
                        self.assertIn(warning, response.json()["error"])
                    else:
                        self.assertContains(response, warning, status_code=400)

    def test_no_unmarked_fallback(self):
        for values in (dict(purpose="quote"),dict(recipient="Buyer"),dict(recipient="甲厂",purpose="sample"),
                       dict(purpose="sample",recipient="a\nb"),dict(recipient="甲厂",purpose="unknown")):
            data = dict(self.options, images=photo(), action="export", **values)
            self.assertEqual(self.client.post(self.url, data).status_code,400)

    def test_jpg_and_tiff_no_sheet(self):
        for fmt, expected in (("jpg", "JPEG"), ("tiff", "TIFF")):
            response = self.client.post(self.url, dict(self.options, images=photo(),
                                         sheet="", action="export", format=fmt))
            with ZipFile(BytesIO(response.content)) as package:
                self.assertEqual(len(package.namelist()), 1)
                with Image.open(package.open(package.namelist()[0])) as image:
                    self.assertEqual(image.format, expected)
                    image.load()

    def test_reject_bad_files_without_partial_export(self):
        def mixed():
            return [photo(), SimpleUploadedFile("broken.jpg", b"invalid"),
                    photo(size=(10001, 1)), photo("TIFF", save_all=True, append_images=[Image.new("RGB", (8, 8))])]
        preview = self.client.post(self.url, dict(self.options, images=mixed())).json()
        self.assertFalse(preview["ok"])
        self.assertEqual(["error" in row for row in preview["rows"]], [False, True, True, True])
        self.assertNotIn("sheet", preview)
        self.assertEqual(self.client.post(self.url, dict(self.options, action="export",
                                                         images=mixed())).status_code, 400)
        self.assertEqual(self.client.post(self.url, dict(self.options, images=[photo() for _ in range(25)])).status_code, 400)
        self.assertEqual(self.client.post(self.url, dict(self.options, color=500, images=photo())).status_code, 400)
