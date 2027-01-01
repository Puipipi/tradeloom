"""Synthetic request-level owner evidence and strict channel boundaries."""
from datetime import timedelta
from email.message import EmailMessage
import json

from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import BusinessQuoteDraft, OwnerCustomerCommunication, OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.customers.service import merge_customers
from workbench.models import Customer, OwnerSku


def eml(text):
    message = EmailMessage()
    message["Subject"] = "Private header"
    message.set_content(text, cte="base64")
    return SimpleUploadedFile("inquiry.eml", message.as_bytes(), "message/rfc822")


class IntakeTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("intake-owner")
        self.other = User.objects.create_superuser("intake-peer")
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.customer = Customer.objects.create(display_name="Shared Synthetic")
        self.profile = OwnerCustomerProfile.objects.create(owner=self.owner, customer=self.customer)
        self.url = reverse("enterprise-workbench-customer-detail", args=[self.customer.pk])
        self.sku = OwnerSku.objects.create(owner=self.owner, sku="SKU-A")
        self.page = self.client.get(self.url)
        self.token = self.client.cookies["csrftoken"].value
        self.inputs = dict(operation="preview_inquiry", authorized="on", received=timezone.localdate(),
                           company=self.customer.display_name, channel="web", reference="FORM-77", sku=self.sku.sku,
                           excerpt="SKU-A 规格 25mm，数量 240 卷，目标价 USD 3/卷，交货 2027-01-12")

    def post(self, status=200, **changes):
        self.profile.refresh_from_db()
        data = dict(self.inputs, revision=self.profile.revision, csrfmiddlewaretoken=self.token)
        result = self.client.post(self.url, dict(data, **changes))
        self.assertEqual(result.status_code, status, str(result.context and result.context.get("inquiry_error")))
        return result

    def review(self, **data):
        page = self.post(**data)
        self.assertContains(page, "保存核对过的摘录")
        return page.context["inquiry_review"]

    def confirm(self, token, status=302, **changes):
        self.profile.refresh_from_db()
        data = dict(operation="confirm_inquiry", revision=self.profile.revision, reviewed="yes",
                    ticket=token, csrfmiddlewaretoken=self.token)
        result = self.client.post(self.url, dict(data, **changes))
        self.assertEqual(result.status_code, status)
        self.profile.refresh_from_db()
        return result

    def test_web_json_preview_and_confirmation(self):
        self.assertContains(self.page, 'enctype="multipart/form-data"')
        body = json.dumps(dict(delivery="2027-03-05", target_price="EUR 3.20/roll", sku="SKU-A",
                               spec="blue 25mm", quantity="240 rolls"))
        review = self.review(excerpt=body)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.details, {})
        self.assertEqual(self.profile.revision, 1)
        lines = [g["quotes"][0] for g in review["record"]["groups"]]
        self.assertEqual([q["line"] for q in lines], [1, 2, 3, 4, 5])
        self.assertEqual(lines[2]["quote"], "240 卷")
        self.assertIn("EUR 3.20", lines[3]["source"])
        self.confirm(review["token"], 409, reviewed="")
        self.confirm(review["token"] + "a", 409)
        self.confirm(review["token"], 400, sku="SKU-B")
        self.confirm(review["token"])
        self.assertEqual(self.profile.details["inquiries"], [review["record"]])
        self.confirm(review["token"], 409)
        self.post(409, excerpt=body, reference="other")
        self.post(409, excerpt="SKU-A 颜色红色")
        self.assertEqual(self.profile.revision, 2)
        self.assertFalse(BusinessQuoteDraft.objects.exists())
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertFalse(mail.outbox)

    def test_channel_history_attributes_only_selected_buyer(self):
        self.confirm(self.review()["token"])
        self.confirm(self.review(channel="alibaba", reference="ALI-7",
                                 excerpt="SKU-A，数量 81 件\nSeller: SKU-A 目标价 USD 98")["token"])
        self.confirm(self.review(channel="mail", reference="MAIL-7", excerpt="",
                                 email_file=eml("SKU-A\n规格: 材质丝绸\n> SKU-A 目标价 USD 44"))["token"])
        call = self.review(channel="phone", reference="CALL-7", excerpt=(
            "卖方：SKU-A 规格 43mm，目标价 USD 51\n买方：SKU-A 数量 98 卷\n"
            "Buyer: SKU-AB 交货 2027-04-15\nBuyer: 目标价 USD 55\n"
            "Buyer: SKU-A 和 SKU-B 目标价 USD 75\nBuyer: SKU-A 目标价 EUR 4.21\n"
            "Seller: SKU-A 目标价 USD 11\nBuyer: SKU-A 目标价 USD 66 可以吗？"))
        self.assertEqual([[q["line"] for q in g["quotes"]] for g in call["record"]["groups"]],
                         [[2], [], [2], [6], []])
        self.confirm(call["token"])
        self.assertEqual(len(self.profile.details["inquiries"]), 4)
        saved = self.client.post(self.url, dict(operation="save_profile", status="lead", revision=5,
                                               csrfmiddlewaretoken=self.token))
        self.assertEqual(saved.status_code, 302)
        page = self.client.get(self.url)
        self.assertEqual(len(page.context["inquiry_history"]), 4)
        for visible in ("FORM-77", "ALI-7", "MAIL-7", "CALL-7", "材质丝绸", "EUR 4.21"):
            self.assertContains(page, visible)
        for absent in ("Private header", "USD 44", "USD 98", "USD 51", "USD 55", "USD 75", "USD 11", "USD 66"):
            self.assertNotContains(page, absent)

    def test_invalid_and_mixed_inputs(self):
        for changes in (dict(authorized=""), dict(company="Other"), dict(reference=""),
                        dict(received=timezone.localdate()+timedelta(days=1)), dict(channel="other"),
                        dict(channel="phone"), dict(excerpt="SKU-AA 规格 20mm"),
                        dict(excerpt="Seller: SKU-A 目标价 USD 4"), dict(excerpt="SKU-A SKU-B 规格 20mm"),
                        dict(excerpt="SKU-A 目标价 USD 4" + "\n"*201), dict(excerpt="text"*3001),
                        dict(excerpt='{"sku":"SKU-A","sku":"SKU-B"}'), dict(excerpt='{"sku":"SKU-A","note":"x"}'),
                        dict(excerpt="买方：SKU-A 目标价 USD 25？"), dict(excerpt="SKU-A 规格待定"),
                        dict(excerpt="SKU-A 每卷 20 米"), dict(reference=["A","B"]),
                        dict(channel="mail", email_file=eml("SKU-A 规格 12mm"))):
            with self.subTest(fields=list(changes)):
                self.post(400, **changes)
        self.post(403, csrfmiddlewaretoken="")
        self.assertFalse(self.profile.details)

    def test_email_rejects_multipart_files_and_html(self):
        for name, content in (("x.exe", b"From: synthetic\n\nSKU-A 12mm"),
                              ("mail.eml", b"x"*65537), ("mail.eml", b"SKU-A 25mm"),
                              ("mail.eml", b"Content-Type: text/html\n\nSKU-A 12mm"),
                              ("mail.eml", b"Content-Type: multipart/mixed; boundary=xx\n\n--xx\nSKU-A 12mm"),
                              ("mail.eml", b"Content-Disposition: attachment\n\nSKU-A 25mm")):
            self.post(400, channel="mail", excerpt="", email_file=SimpleUploadedFile(name, content))
        self.post(400, attachment=eml("SKU-A 12mm"))
        self.post(400, channel="mail", excerpt="", email_file=[eml("test"), eml("test")])
        self.assertFalse(self.profile.details)

    def test_owner_and_review_identity(self):
        token = self.review()["token"]
        self.sku.active = False
        self.sku.save()
        self.confirm(token, 409)
        self.post(400)
        self.sku.active = True
        self.sku.save()
        self.confirm(token)
        peer = OwnerCustomerProfile.objects.create(owner=self.other, customer=self.customer)
        OwnerSku.objects.create(owner=self.other, sku="SKU-A")
        self.client.force_login(self.other)
        page = self.client.get(self.url)
        self.token = self.client.cookies["csrftoken"].value
        self.assertNotContains(page, "FORM-77")
        self.confirm(token, 409, revision=1)
        self.assertFalse(peer.communications.exists())
        self.client.force_login(self.owner)
        self.client.get(self.url)
        self.token = self.client.cookies["csrftoken"].value
        self.profile.archived = True
        self.profile.save()
        self.post(409)
        self.assertNotContains(self.client.get(self.url), 'value="preview_inquiry"')

    def test_preview_expiry_revision_and_limit(self):
        from unittest.mock import patch
        with patch("django.core.signing.TimestampSigner.timestamp", return_value="a"):
            token = self.review()["token"]
        self.confirm(token, 409)
        review = self.review()
        self.profile.revision += 1
        self.profile.save()
        self.confirm(review["token"], 409)
        self.profile.details["inquiries"] = [review["record"]] * 50
        self.profile.save()
        self.post(409, reference="51", excerpt="SKU-A 数量 5 卷")

    def test_unlabelled_seller_continuation_is_not_buyer(self):
        rows = self.review(channel="alibaba", excerpt=(
            "SKU-A，数量 50 件\nSeller: See our proposal\nSKU-A 目标价 USD 16"))
        self.assertEqual(rows["record"]["groups"][3]["quotes"], [])
        self.post(400, excerpt='{"sku":"SKU-A","spec":"\\ud800"}')

    def test_merge_history_and_duplicate(self):
        self.confirm(self.review()["token"])
        target = Customer.objects.create(display_name="New shared")
        merge_customers(self.customer.pk, target.pk, "synthetic")
        self.post(404)
        self.url = reverse("enterprise-workbench-customer-detail", args=[target.pk])
        self.assertContains(self.client.get(self.url), "FORM-77")
        primary = OwnerCustomerProfile.objects.create(owner=self.owner, customer=target)
        self.profile = primary
        self.post(409, company=target.display_name)
        self.assertFalse(primary.details)
