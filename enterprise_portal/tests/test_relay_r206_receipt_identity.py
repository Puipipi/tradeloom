"""A signed purchase receipt must bind exactly one draft choice and one original."""
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from enterprise_portal.models import PurchaseDraft, PurchaseReceipt, TradeOrder
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.tests.test_intake_parser import _synthetic_png, _synthetic_jpeg
from . import test_trade_handoff as flow
from . import test_purchase_return as returns


class ReceiptIdentityTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = get_user_model().objects.create_superuser("r206-owner", email="r206@example.test")
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-deadlines")
        self.order = TradeOrder.objects.create(owner=self.owner, number="R206", customer="模拟", due=flow.day(), currency="CNY")
        self.day = flow.day(-1)
        self.raw = _synthetic_png()

    def test_ambiguous_draft_or_original_does_not_lock_the_signed_receipt(self):
        for case in ("draft", "attachment", "received", "revision", "action", "contract"):
            with self.subTest(field=case):
                entry = returns.PurchaseReturnBoundaries.record(self, "PO-" + case)

                def version(edition):
                    return PurchaseDraft.objects.create(order=self.order, vendor=entry.vendor, purchase=entry.purchase,
                                                        edition=edition, content=b"test", revision=1, dated=self.day,
                                                        reason="模拟")

                first, second = version("A"), version("B")
                upload = SimpleUploadedFile("original.png", self.raw)
                data = dict(action="file", revision=1, received=f"{self.day}T01:00", verified="on",
                            attachment=upload, draft=first.pk)
                extra = dict(draft=second.pk, attachment=SimpleUploadedFile("other.jpg", _synthetic_jpeg()),
                             received=f"{self.day}T02:00", revision=0, action="save")
                url = f"{self.url}?contract={entry.pk}"
                if case == "contract":
                    prior = returns.PurchaseReturnBoundaries.record(self, "PO-prior")
                    url = f"{self.url}?contract={prior.pk}&contract={entry.pk}"
                else:
                    data[case] = [extra[case], data[case]]
                response = self.client.post(url, data)
                entry.refresh_from_db()
                self.assertFalse(PurchaseReceipt.objects.filter(record=entry).exists())
                self.assertEqual(entry.revision, 1)
                self.assertEqual(response.status_code, 400)
