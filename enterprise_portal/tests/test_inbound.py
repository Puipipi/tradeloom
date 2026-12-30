"""Owner catalog planning + saved HTML checks, using only synthetic records."""
import json
from copy import deepcopy

from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from enterprise_portal.models import OwnerPostPlan
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import OwnerSku


class InboundTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("owner-post")
        self.other = User.objects.create_superuser("other-post")
        self.catalog = reverse("enterprise-catalog-images")
        self.url = self.catalog + "?inbound=1"
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.sku = OwnerSku.objects.create(owner=self.owner, sku="R-20", name="蓝色双面缎带",
                                            material="100%涤纶", size="25mm × 20m", series="cost 2345")
        OwnerSku.objects.create(owner=self.other, sku="OTHER-4", name="Other")
        OwnerSku.objects.create(owner=self.owner, sku="OLD-3", name="Old", active=False)
        self.assertContains(self.client.get(self.catalog), "?inbound=1")
        self.first = self.client.get(self.url)
        self.token = self.client.cookies["csrftoken"].value
        self.inputs = dict(action="prepare", purpose="wrap", unit="roll", minimum=21, pack=3,
                           start="2031-04-06T08:00", interval=3, verified="on", ticket=self.first.context["rows"][0].ticket)

    def post(self, fields, status=200):
        data = {"csrfmiddlewaretoken": self.token, **fields}
        result = self.client.post(self.url, data)
        self.assertEqual(result.status_code, status, result.content[:200])
        return result

    def test_all_targets_are_specific_and_private(self):
        self.assertNotContains(self.first, "OTHER-4")
        self.assertNotContains(self.first, "OLD-3")
        self.assertContains(self.first, "25 mm × 20 m")
        self.assertContains(self.first, 'name="minimum"')
        page = self.post(self.inputs)
        entries = page.context["plan"]["entries"]
        self.assertEqual([row["target"] for row in entries], ["LinkedIn", "Facebook", "TikTok", "抖音"])
        self.assertEqual(entries[-1]["when"], "2031-04-15T08:00")
        self.assertIn("Minimum order: 21 rolls", entries[0]["copy"])
        self.assertIn("colours", entries[1]["copy"])
        self.assertIn("#ProductDetails", entries[2]["copy"])
        self.assertIn("礼品包装", entries[3]["copy"])
        listings = page.context["listings"]
        self.assertEqual([row[0] for row in listings], ["Alibaba.com", "Made-in-China.com", "Amazon"])
        self.assertIn("quantity and destination", listings[0][2])
        self.assertIn("Order unit: roll", listings[1][2])
        self.assertIn("3 rolls per pack", listings[2][1])
        self.assertNotIn("21 rolls", listings[2][2])
        for _, title, body, why, step in listings:
            self.assertIn("25 mm", title)
            self.assertIn("Polyester", body)
            self.assertTrue(why and step)
        self.assertContains(page, "Blue double-sided Satin ribbon")
        self.assertContains(page, reverse("enterprise-owner-page-review"))
        self.assertContains(page, "发布后")
        self.assertNotContains(page, "cost 2345")
        self.assertNotIn("R-20", str(page.context["plan"]))
        self.assertFalse(OwnerPostPlan.objects.exists())
        self.assertFalse(mail.outbox)

    def test_edit_reopen_stale_and_isolation(self):
        preview = self.post(self.inputs)
        plan = preview.context["plan"]
        plan["entries"][2].update(copy="A closer look at the weave", when="2031-04-01T16:34")
        payload = dict(action="save", checked="yes", ticket=preview.context["ticket"], plan=json.dumps(plan))
        self.post(payload)
        self.post(payload, 409)
        saved = OwnerPostPlan.objects.get()
        self.assertEqual(saved.owner, self.owner)
        self.assertEqual(saved.plan["entries"][0]["target"], "TikTok")
        ticket = self.client.get(self.url).context["rows"][0].ticket
        opened = self.post(dict(action="open", ticket=ticket))
        self.assertEqual(opened.context["plan"], saved.plan)
        self.assertContains(opened, "A closer look at the weave")
        self.post(dict(payload, ticket=opened.context["ticket"]))
        saved.refresh_from_db()
        self.assertEqual(saved.revision, 2)
        self.post(dict(action="open", ticket=ticket), 409)
        self.client.force_login(self.other)
        self.token = self.client.get(self.url).wsgi_request.COOKIES["csrftoken"]
        self.assertNotContains(self.client.get(self.url), "R-20")
        self.post(payload, 403)
        self.post(dict(action="open", ticket=ticket), 403)
        self.client.force_login(User.objects.create_user("staff-post"))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(OwnerPostPlan.objects.count(), 1)

    def test_invalid_claims_or_dates_never_replace(self):
        page = self.post(self.inputs)
        clean = page.context["plan"]
        ticket = page.context["ticket"]
        for change in (dict(target="Other"), dict(when="2031-02-29T10:35"), dict(title="Cost 40"),
                       dict(copy="bad@example.com"), dict(copy="认证产品"), dict(copy="ISO certified"),
                       dict(copy="Call 12345678"), dict(copy=""), dict(copy="X"*2401), dict(secret="x"),
                       dict(copy="😀"*1201), dict(title="😀"*101)):
            edited = deepcopy(clean)
            edited["entries"][0].update(change)
            self.post(dict(action="save", ticket=ticket, checked="yes", plan=json.dumps(edited)), 400)
        self.post(dict(action="save", ticket=ticket, checked="no", plan=json.dumps(clean)), 400)
        self.sku.size = "32mm"
        self.sku.save()
        self.post(dict(action="save", ticket=ticket, checked="yes", plan=json.dumps(clean)), 409)
        self.assertFalse(OwnerPostPlan.objects.exists())

    def test_unknown_description_requires_restricted_manual_facts(self):
        self.sku.name = "成本 9000 john@example.com"
        self.sku.material = "FDA certified"
        self.sku.size = "contact 12345678"
        self.sku.save()
        page = self.client.get(self.url)
        self.assertContains(page, "手动选择")
        self.assertNotContains(page, "john@example.com")
        data = dict(self.inputs, ticket=page.context["rows"][0].ticket)
        self.post(data, 400)
        data.update(name="织带", material="棉", size="22 mm")
        for changed in (dict(size="contact 123"), dict(name="john@example.com"), dict(material="Certified")):
            self.post(dict(data, **changed), 400)
        result = self.post(data)
        self.assertContains(result, "Webbing · Cotton · 22 mm")
        for text in ("john@example.com", "9000", "FDA certified", "12345678"):
            self.assertNotContains(result, text)
        self.post(dict(action="save", checked="yes", plan=json.dumps(result.context["plan"]),
                       ticket=result.context["ticket"]))
        opened = self.post(dict(action="open", ticket=self.client.get(self.url).context["rows"][0].ticket))
        self.assertContains(opened, "Webbing · Cotton · 22 mm")
        self.sku.refresh_from_db()
        self.assertEqual(self.sku.material, "FDA certified")

    def test_invalid_input_and_source_changes(self):
        for bad in (dict(interval=0), dict(minimum=-1), dict(pack=0), dict(verified="no"), dict(unit="secret"),
                    dict(start="2099-12-30T16:00"), dict(ticket=["a", "b"]), dict(customer="secret")):
            self.post(dict(self.inputs, **bad), 400)
        self.post(dict(self.inputs, csrfmiddlewaretoken=""), 403)
        self.sku.active = False
        self.sku.save()
        self.post(self.inputs, 404)
        self.assertFalse(OwnerPostPlan.objects.exists())

    def test_check_saved_page_uses_existing_review(self):
        url = reverse("enterprise-owner-page-review")
        data = b'<html><head><meta name="robots" content="noindex"></head><body><h1>Pvt</h1><h1>Pvt</h1></body></html>'
        page = self.client.post(url, dict(csrfmiddlewaretoken=self.token, page=SimpleUploadedFile("page.html", data)))
        for expected in ("发现禁止收录标记", "2 个一级标题", "请保留访问限制", "实际收录状态", "?inbound=1"):
            self.assertContains(page, expected)
        self.assertNotContains(page, "Pvt")
        self.assertContains(page, "本地日历")
        self.assertFalse(OwnerPostPlan.objects.exists())
