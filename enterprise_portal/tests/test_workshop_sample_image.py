"""Opt-in previews on the existing production plan and assigned reporting routes."""
from html import unescape
from io import BytesIO
import re
from zipfile import ZipFile

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from PIL import Image, PngImagePlugin

from enterprise_portal.models import OrderAttachment, TradeOrder, TradeStep
from enterprise_portal.testing import EmailVerifiedTestCase
from . import test_trade_handoff as flow

day = flow.day


def picture(color="red", size=(1000, 500)):
    buf = BytesIO()
    info = PngImagePlugin.PngInfo()
    info.add_text("Comment", "PRIVATE-METADATA")
    Image.new("RGB", size, color).save(buf, "PNG", pnginfo=info)
    return SimpleUploadedFile("PRIVATE-UPLOAD.png", buf.getvalue(), "image/png")


class WorkshopImageTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(flow.TradeHandoffTests.setUpTestData.__func__)
    verified_client = flow.TradeHandoffTests.verified_client
    step = flow.TradeHandoffTests.step
    step_url = flow.TradeHandoffTests.step_url

    def setUp(self):
        super().setUp()
        self.client, self.csrf = self.verified_client()
        self.ops = reverse("enterprise-trade-operations")
        self.shipping = reverse("enterprise-trade-shipping")
        self.order = TradeOrder.objects.create(owner=self.owner, number="Image", customer="PRIVATE-CUSTOMER",
                                               currency="CNY", due=day(10))
        self.worker = get_user_model().objects.create_user(username="worker-image")
        self.staff = flow.fixtures.EmailVerifiedClient(enforce_csrf_checks=True)
        self.staff.force_login(self.worker)
        self.url = self.step_url("plan")
        self.tasks = reverse("enterprise-trade-tasks") + f"?order={self.order.pk}&tab=report"
        self.designs, self.seals, self.plans = {}, {}, {}
        for n, code in enumerate(("A", "B"), 1):
            self.designs[code] = self.step("design", item=code, name="带", request="测试", spec="卷带",
                                          color="红", qty=100, per_box=50, sample="样")
            self.step("material", item=code, material="M"+code, category="标准件", spare=0, vendor="测试",
                      name="样", purchase="P", tax="含税", arrival=day(), sequence=n, checks="对样",
                      unit="码", usage=1, unit_price=2)
            self.seals[code] = self.step("sample", action="proof", item=code, version="V1", decision="确认封样",
                                         location="同一柜", checkpoint="SHARED-"+code, evidence="PRIVATE-REPLY")
        self.review = self.step("review", decision="核对通过", sample="样", note="核对")
        for code in ("A", "B"):
            self.plans[code] = self.step("plan", item=code, process="卷带", station="ST-"+code, operator="班",
                                         start=day(), task_sample="同一柜", machines=1, workers=1, rate=100, sequence=1)
        self.step("assign", member=self.worker.username, duty="report", method="分配")

    def post(self, photo=None, **changes):
        data = dict(action="share_sample_image", plan_id=self.plans["A"].pk, seal_id=self.seals["A"].pk,
                    current="", revision=self.order.revision, csrfmiddlewaretoken=self.csrf, confirm_share="on")
        data.update(changes)
        if photo is not None:
            data["photo"] = photo
        result = self.client.post(self.url, data)
        self.order.refresh_from_db()
        return result

    def share(self, photo=None, **changes):
        self.assertEqual(self.post(photo or picture(), **changes).status_code, 302)
        page = self.staff.get(self.tasks)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, "PRIVATE-")
        self.assertNotContains(page, "share_sample_image")
        self.assertContains(page, 'alt="A 确认样图"', count=1)
        links = re.findall(r'&amp;workshop_image=([a-f0-9-]{36})', page.content.decode())
        self.assertEqual(len(links), 1)
        src = re.search(r'<img[^>]+src="([^"]*workshop_image=[^"]+)"', page.content.decode())[1]
        self.assertEqual(self.tasks.split("?")[0] + unescape(src), self.path(links[0]))
        return links[0]

    def path(self, key, item="A", base=None):
        return f"{base or self.tasks}&plan_id={self.plans[item].pk}&workshop_image={key}"

    def test_explicit_copy_is_bounded_private_and_outside_order_history_or_exports(self):
        page = self.client.get(self.url)
        self.assertContains(page, 'name="confirm_share" required>', count=2)
        self.assertNotContains(page, 'value="withdraw_sample_image"')
        self.assertContains(page, f'name="seal_id" value="{self.seals["A"].pk}"', count=1)
        self.assertContains(page, f'name="plan_id" value="{self.plans["A"].pk}"', count=1)
        self.assertNotContains(self.staff.get(self.tasks), "workshop_image=")
        docs = self.step_url("documents")
        result = self.client.post(docs, dict(action="file_original", category="产前样", reference="同一柜",
            confirm_file="on", attachment=picture("blue"), revision=self.order.revision, csrfmiddlewaretoken=self.csrf))
        self.assertEqual(result.status_code, 302)
        self.order.refresh_from_db()
        before = self.order.steps.count()
        self.assertNotContains(self.staff.get(self.tasks), "workshop_image=")
        key = self.share()
        self.assertContains(self.client.get(self.url), 'value="withdraw_sample_image"', count=1)
        with CaptureQueriesContext(connection) as queries:
            image = self.staff.get(self.path(key))
        self.assertFalse(any("enterprise_portal_orderattachment" in q["sql"] for q in queries))
        self.assertEqual(image["Content-Type"], "image/jpeg")
        self.assertEqual(image["X-Content-Type-Options"], "nosniff")
        self.assertIn("no-store", image["Cache-Control"])
        self.assertIn("private", image["Cache-Control"])
        self.assertLessEqual(len(image.content), 512*1024)
        self.assertNotIn(b"PRIVATE-METADATA", image.content)
        with Image.open(BytesIO(image.content)) as img:
            self.assertEqual(img.size, (768, 384))
            self.assertGreater(img.getpixel((10, 10))[0], 230)
            self.assertFalse(img.getexif())
        self.assertEqual(self.client.get(self.path(key, base=self.url)).content, image.content)
        self.assertEqual(self.order.steps.count(), before)
        self.assertEqual(OrderAttachment.objects.count(), 1)
        self.assertNotContains(self.staff.get(reverse("enterprise-trade-tasks")), key)
        bundle = self.client.post(docs, dict(action="evidence", originals="on", revision=self.order.revision,
                                             csrfmiddlewaretoken=self.csrf))
        self.assertEqual(bundle["Content-Type"], "application/zip")
        with ZipFile(BytesIO(b"".join(bundle.streaming_content))) as archive:
            entries = [archive.read(name) for name in archive.namelist()]
        self.assertTrue(any(b"PRIVATE-METADATA" in entry for entry in entries))
        self.assertFalse(any(image.content in entry or key.encode() in entry for entry in entries))

    def test_wrong_order_item_role_and_revoked_assignment_are_denied(self):
        key = self.share()
        url = self.path(key)
        self.assertEqual(self.staff.get(self.path(key, "B")).status_code, 404)
        self.assertEqual(self.staff.get(url + "&plan_id=2").status_code, 403)
        self.assertEqual(self.staff.get(url, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        self.assertEqual(self.staff.get(self.path(key, base=self.url)).status_code, 403)
        self.assertEqual(self.staff.get(url.replace("tab=report", "tab=plan")).status_code, 403)
        peer, token = self.verified_client(self.other_owner)
        self.assertEqual(peer.get(self.path(key, base=self.url)).status_code, 404)
        revoke = dict(action="withdraw_sample_image", plan_id=self.plans["A"].pk, current=key,
                      revision=self.order.revision, csrfmiddlewaretoken=token)
        self.assertEqual(peer.post(self.url, revoke).status_code, 404)
        revoke["csrfmiddlewaretoken"] = re.search(
            rb'name="csrfmiddlewaretoken" value="([^"]+)"', self.staff.get(self.tasks).content)[1].decode()
        self.assertEqual(self.staff.post(self.tasks, revoke).status_code, 403)
        self.assertEqual(self.staff.get(url).status_code, 200)
        other = TradeOrder.objects.create(owner=self.owner, number="Other", customer="测试", currency="CNY", due=day(4))
        other.assignments.create(member=self.worker, duty="report")
        self.assertEqual(self.staff.get(url.replace(str(self.order.pk), str(other.pk))).status_code, 404)
        self.step("assign", member=self.worker.username, duty="stock", method="分配")
        self.order.assignments.create(member=self.registrar, duty="report")
        self.step("assign", member=self.worker.username, duty="report", method="撤回")
        self.assertEqual(self.staff.get(url).status_code, 403)

    def test_no_opt_in_bad_image_unrelated_seal_or_stale_form_cannot_replace(self):
        key = self.share()
        rev = self.order.revision
        before = self.staff.get(self.path(key)).content
        moving = BytesIO()
        Image.new("RGB", (4, 4), "red").save(moving, "PNG", save_all=True,
                                             append_images=[Image.new("RGB", (4, 4), "blue")])
        for invalid, changes in (
            (picture(), {"confirm_share": ""}),
            (picture(), {"seal_id": self.seals["B"].pk}),
            (picture(), {"revision": rev-1}),
            (picture(), {"extra": picture()}),
            (None, {}),
            (SimpleUploadedFile("moving.png", moving.getvalue()), {}),
            (SimpleUploadedFile("fake.jpg", b"fake"), {}),
            (SimpleUploadedFile("too.png", b"x"*(2*1024*1024+1)), {}),
            (picture(size=(2200,2000)), {}),
        ):
            result = self.post(invalid, current=key, **changes)
            self.assertContains(result, 'role="alert"')
            self.assertEqual(self.order.revision, rev)
            self.assertEqual(self.staff.get(self.path(key)).content, before)
        self.assertEqual(self.post(picture(), current=key, csrfmiddlewaretoken="bad").status_code, 403)

    def test_jpeg_orientation_is_applied_and_transparent_pixels_are_discarded(self):
        data, meta = BytesIO(), Image.Exif()
        meta[274], meta[270] = 6, "PRIVATE-DESCRIPTION"
        Image.new("RGB", (256, 32), "red").save(data, "JPEG", exif=meta)
        key = self.share(SimpleUploadedFile("sample.jpg", data.getvalue(), "image/jpeg"))
        result = self.staff.get(self.path(key))
        self.assertNotIn(b"PRIVATE-DESCRIPTION", result.content)
        with Image.open(BytesIO(result.content)) as clean:
            self.assertEqual(clean.size, (32, 256))
            self.assertFalse(clean.getexif())
        data = BytesIO()
        Image.new("RGBA", (10, 10), (255, 0, 0, 0)).save(data, "PNG")
        new_key = self.share(SimpleUploadedFile("sample.png", data.getvalue(), "image/png"), current=key)
        with Image.open(BytesIO(self.staff.get(self.path(new_key)).content)) as clean:
            self.assertEqual(clean.getpixel((5, 5)), (255, 255, 255))

    def test_replacement_and_withdrawal_expire_old_urls(self):
        key = self.share()
        next_key = self.share(current=key)
        self.assertNotEqual(key, next_key)
        self.assertEqual(self.staff.get(self.path(key)).status_code, 404)
        self.assertContains(self.post(current=key, action="withdraw_sample_image"), 'role="alert"')
        self.assertEqual(self.staff.get(self.path(next_key)).status_code, 200)
        self.assertEqual(self.post(current=next_key, action="withdraw_sample_image").status_code, 302)
        self.assertEqual(self.staff.get(self.path(next_key)).status_code, 404)
        self.assertNotContains(self.staff.get(self.tasks), "workshop_image=")
        self.assertFalse(apps.get_model("enterprise_portal", "WorkshopSampleImage").objects.exists())

    def test_historical_pending_rejected_or_new_approval_and_design_never_restore_old_grant(self):
        # Current forms lock after planning. Append isolated historical changes to exercise read-time revalidation.
        for kind, details in (
            ("proof", dict(self.seals["A"].details, decision="待客户确认")),
            ("proof", dict(self.seals["A"].details, decision="退回整改")),
            ("proof", dict(self.seals["A"].details, version="V2")),
            ("design", dict(self.designs["A"].details, color="蓝")),
            ("review", dict(self.review.details)),
            ("release", dict(channel="电放", proof="已确认")),
        ):
            with self.subTest(kind=kind, decision=details.get("decision")):
                with transaction.atomic():
                    self.order.refresh_from_db()
                    key = self.share()
                    TradeStep.objects.create(order=self.order, actor=self.owner, kind=kind, details=details)
                    if kind == "proof":
                        TradeStep.objects.create(order=self.order, actor=self.owner, kind="review", details=self.review.details)
                    self.assertEqual(self.staff.get(self.path(key)).status_code, 404)
                    self.assertNotContains(self.staff.get(self.tasks), "workshop_image=")
                    self.assertContains(self.client.get(self.url), "已失效</summary>", count=1)
                    self.assertEqual(self.post(action="withdraw_sample_image", current=key).status_code, 302)
                    transaction.set_rollback(True)

    def test_incomplete_seal_does_not_authorize_the_upload_even_with_a_new_review(self):
        proof = TradeStep.objects.create(order=self.order, actor=self.owner, kind="proof",
                                         details=dict(self.seals["A"].details, evidence=""))
        TradeStep.objects.create(order=self.order, actor=self.owner, kind="review", details=self.review.details)
        self.assertContains(self.post(picture(), seal_id=proof.pk), 'role="alert"')
        self.assertNotContains(self.staff.get(self.tasks), "workshop_image=")

    def test_a_fresh_review_requires_the_owner_to_choose_a_new_copy(self):
        key = self.share()
        TradeStep.objects.create(order=self.order, actor=self.owner, kind="review", details=self.review.details)
        self.assertEqual(self.staff.get(self.path(key)).status_code, 404)
        current = self.share(picture("blue"), current=key)
        self.assertEqual(self.staff.get(self.path(key)).status_code, 404)
        with Image.open(BytesIO(self.staff.get(self.path(current)).content)) as image:
            self.assertGreater(image.getpixel((10, 10))[2], 230)
