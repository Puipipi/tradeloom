"""Consent, bounded provider I/O and post-transport identity rechecks."""
from datetime import timedelta
import json
from unittest.mock import patch
from urllib.parse import urlencode

from django.contrib.auth.models import User
from django.core import mail
from django.db import connection
from django.test import TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from enterprise_portal import customer_draft_choice as choice
from enterprise_portal.customer_drafts import TEXTS
from enterprise_portal.models import OwnerCustomerCommunication, OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from workbench.models import Customer, OwnerSku


def envelope(content='{"opening":"warm","ask":"samples"}', finish="stop", **extras):
    message = dict(role="assistant", content=content, **extras)
    return json.dumps({"choices": [{"finish_reason": finish, "message": message}]}).encode()


class DraftFixture:
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("draft-owner")
        self.customer = Customer.objects.create(display_name="FixturePrivateName")
        self.profile = OwnerCustomerProfile.objects.create(
            owner=self.owner, customer=self.customer, details={"tax_id": "TestTax76", "main_email": "sales@desk.example"})
        self.sku = OwnerSku.objects.create(owner=self.owner, sku="PRIVATE-47", name="SecretLocalName")
        self.url = reverse("enterprise-workbench-customer-detail", args=[self.customer.pk])
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.key = self.enterContext(patch.object(choice, "_key", return_value="synthetic-key"))
        self.opener = self.enterContext(patch.object(choice.http, "build_opener"))
        self.open = self.opener.return_value.open
        self.response = self.open.return_value.__enter__.return_value
        self.response.status = 200
        self.response.read.return_value = envelope()
        self.page = self.client.get(self.url)
        self.fields = dict(operation="preview_update", revision=1, sku=self.sku.sku, product="RibbonPersonal",
                           locale="en", topic="new", tone="warm", purpose="sample", assist="deepseek_once",
                           csrfmiddlewaretoken=self.client.cookies["csrftoken"].value)

    def submit(self, **overrides):
        return self.client.post(self.url, urlencode(dict(self.fields, **overrides), doseq=True),
                                content_type="application/x-www-form-urlencoded")


class DraftChoiceTests(DraftFixture, EmailVerifiedTestCase):
    def test_local_by_default_and_generic_only_on_request(self):
        self.assertContains(self.page, 'name="assist" value="deepseek_once"')
        self.assertContains(self.page, "可能产生费用")
        del self.fields["assist"]
        self.assertContains(self.submit(), "本地模板草稿")
        self.key.assert_not_called()
        self.open.assert_not_called()
        for locale, phrase in (("zh", "如何看样"), ("en", "information about samples"),
                               ("es", "sobre muestras"), ("fr", "les échantillons")):
            for topic in ("new", "update"):
                page = self.submit(assist="deepseek_once", locale=locale, topic=topic)
                self.assertContains(page, "AI 已选择开场")
                draft = page.context["update_preview"]
                self.assertIn(phrase, draft["body"])
                self.assertIn(TEXTS[locale][-1], draft["body"])
                self.assertIn("RibbonPersonal", draft["subject"])
                self.assertIn("RibbonPersonal", draft["body"])
                req = self.open.call_args.args[0]
                self.assertEqual(req.full_url, "https://api.deepseek.com/chat/completions")
                self.assertEqual(self.open.call_args.kwargs, {"timeout": 8})
                payload = json.loads(req.data)
                self.assertEqual(payload["model"], choice.MODEL)
                self.assertEqual(payload["messages"][0]["content"], choice._SYSTEM)
                self.assertEqual(len(payload["messages"]), 2)
                self.assertEqual(json.loads(payload["messages"][1]["content"]),
                                 dict(locale=locale, topic=topic, tone="warm", purpose="sample"))
                self.assertIsInstance(self.opener.call_args.args[0], choice.NoRedirect)
                for private in ("RibbonPersonal", self.sku.sku, self.customer.display_name,
                                "TestTax76", "sales@desk.example", "SecretLocalName", "synthetic-key"):
                    self.assertNotIn(private, str(payload))
                self.assertNotContains(page, "synthetic-key")
        self.assertEqual(self.open.call_count, 8)
        self.response.read.assert_called_with(32769)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.revision, 1)
        self.assertEqual(self.profile.details, {"tax_id": "TestTax76", "main_email": "sales@desk.example"})
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertFalse(mail.outbox)

    def test_selection_actually_changes_wording_and_question(self):
        for purpose, ask, fragment in [("details", "colours", "Which colours"), ("timing", "pause", "a pause"),
                                       ("sample", "swatches", "colour swatch")]:
            self.response.read.return_value = envelope(json.dumps({"opening": "direct", "ask": ask}))
            result = self.submit(tone="brief", purpose=purpose)
            draft = result.context["update_preview"]["body"]
            self.assertIn(fragment, draft)
            self.assertNotIn("hope you", draft)
            self.assertIn(TEXTS["en"][-1], draft)

    def test_bad_responses_only_offer_labelled_local_fallback(self):
        self.key.return_value = ""
        local = self.submit()
        self.assertContains(local, "已改用本地模板")
        self.open.assert_not_called()
        self.key.return_value = "synthetic-key"
        for raw in (envelope('{"opening":"warm","ask":"samples","copy":"MODEL-LEAK"}'),
                    envelope('{"opening":"warm","opening":"direct","ask":"samples"}'),
                    envelope('{"opening":"warm","ask":"pause"}'), envelope(finish="length"),
                    envelope(tool_calls=[{}]), envelope(refusal="MODEL-LEAK"), b"x"*32769, b"not json"):
            self.response.read.return_value = raw
            page = self.submit()
            self.assertContains(page, "已改用本地模板")
            self.assertNotContains(page, "MODEL-LEAK")
            self.assertEqual(page.context["update_preview"], local.context["update_preview"])
        self.open.side_effect = TimeoutError("synthetic-key")
        page = self.submit()
        self.assertContains(page, "已改用本地模板")
        self.assertNotContains(page, "synthetic-key")

    def test_denials_before_configuration_or_call(self):
        other = User.objects.create_superuser("other-draft")
        OwnerSku.objects.create(owner=other, sku="FOREIGN")
        for values in (dict(assist="no"), dict(assist=["deepseek_once"] * 2), dict(purpose=""),
                       dict(purpose="ask directly"), dict(tone="free"), dict(locale="unknown"),
                       dict(sku="FOREIGN"), dict(product="line\nbreak"), dict(topic="other"),
                       dict(url="https://other.example/")):
            self.assertEqual(self.submit(**values).status_code, 400, values)
        self.assertEqual(self.submit(revision=0).status_code, 409)
        self.assertEqual(self.submit(csrfmiddlewaretoken="").status_code, 403)
        self.profile.details["outreach"] = "stop"
        self.profile.save()
        self.assertEqual(self.submit().status_code, 409)
        self.owner.is_superuser = False
        self.owner.save()
        self.assertEqual(self.submit().status_code, 403)
        self.key.assert_not_called()
        self.open.assert_not_called()


class DraftRaceTests(DraftFixture, TransactionTestCase):
    def interrupt(self, change, status=409, fail=False):
        def read(limit):
            self.assertFalse(connection.in_atomic_block)
            change()
            if fail:
                raise TimeoutError
            return envelope()

        self.response.read.side_effect = read
        page = self.submit()
        self.assertEqual(page.status_code, status)
        self.assertNotContains(page, "RibbonPersonal", status_code=status)
        self.open.assert_called_once()
        self.assertFalse(OwnerCustomerCommunication.objects.exists())
        self.assertFalse(mail.outbox)

    def test_revoked_role(self):
        self.interrupt(lambda: User.objects.filter(pk=self.owner.pk).update(is_superuser=False), 403)

    def test_changed_revision(self):
        self.interrupt(lambda: OwnerCustomerProfile.objects.filter(pk=self.profile.pk).update(revision=2))

    def test_disabled_sku(self):
        self.interrupt(lambda: OwnerSku.objects.filter(pk=self.sku.pk).update(active=False))

    def test_identical_code_replaced(self):
        def replace():
            OwnerSku.objects.filter(pk=self.sku.pk).update(sku="old")
            OwnerSku.objects.create(owner=self.owner, sku=self.sku.sku)
        self.interrupt(replace)

    def test_stop_blocks_even_fallback(self):
        self.interrupt(lambda: OwnerCustomerProfile.objects.filter(pk=self.profile.pk).update(
            details={"outreach": "stop"}), fail=True)

    def test_contact_interval(self):
        self.interrupt(lambda: OwnerCustomerProfile.objects.filter(pk=self.profile.pk).update(
            details={"outreach_after": str(timezone.localdate() + timedelta(days=7))}))

    def test_inherited_stop(self):
        def stop():
            old = Customer.objects.create(display_name="merged", merged_into=self.customer)
            OwnerCustomerProfile.objects.create(owner=self.owner, customer=old, details={"outreach": "stop"})
        self.interrupt(stop)
