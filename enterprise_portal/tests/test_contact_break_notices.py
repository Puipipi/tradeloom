"""Synthetic owner directory snapshots. No outbound calls or real profiles."""
import json
from datetime import datetime, timezone
from unittest.mock import patch

from django.contrib.auth.models import Permission, User
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from enterprise_portal import customer_followups, customer_insights
from enterprise_portal.email_login import VERIFIED, fingerprint
from enterprise_portal.models import OwnerCustomerFollowupAction, OwnerCustomerFollowupPrediction, OwnerCustomerProfile
from workbench.models import Customer, CustomerAlias


@override_settings(ROOT_URLCONF="config.enterprise_urls")
class ContactBreakNoticesTests(TestCase):
    now = datetime(2027, 1, 2, 1, tzinfo=timezone.utc)

    def setUp(self):
        self.owner = User.objects.create(username="break-owner", is_superuser=True)
        self.other = User.objects.create(username="break-peer", is_superuser=True)
        self.enterContext(patch.object(customer_insights.timezone, "now", return_value=self.now))

    def profile(self, name, dates="2027-01-02", *, owner=None, customer=None, status="active", archived=False, **details):
        return OwnerCustomerProfile.objects.create(
            owner=owner or self.owner, customer=customer or Customer.objects.create(display_name=name),
            archived=archived, status=status,
            details={"timezone": "UTC", **({"contact_breaks": dates} if dates is not None else {}), **details},
        )

    def directory(self, user=None, *, verified=True, version="", initial=False, **filters):
        headers = {} if initial else {"HTTP_X_TRADELOOM_PANEL": "fixture", "HTTP_X_TRADELOOM_VERSION": version}
        req = RequestFactory().get(reverse("enterprise-workbench-customers"), filters, **headers)
        req.user = user or self.owner
        req.session = {VERIFIED: fingerprint(req.user)} if verified else {}
        req.enterprise_policy_revision = "fixture"
        return customer_insights.directory(req)

    def panel(self, user=None, **filters):
        response = self.directory(user, **filters)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        return json.loads(response.content)

    def test_owner_timezone_range_links_and_refresh_after_stop(self):
        west = self.profile("West", "2026-12-31..2027-01-01", timezone="America/Los_Angeles",
                            display_name="West <private>", notes="never show this note")
        self.profile("East", "2027-01-01", timezone="Asia/Tokyo")
        initial = self.directory(initial=True, sort="name")
        self.assertContains(initial, '<aside aria-label="客户休假">', count=1)
        result = self.panel(sort="name")
        self.assertIn("客户休假", result["html"])
        notice = result["html"].split("</aside>")[0]
        self.assertIn("West &lt;private&gt;", notice)
        self.assertIn("2027-01-01", notice)
        self.assertIn("2026-12-31", notice)
        self.assertIn("休假中", notice)
        self.assertNotIn("East", notice)
        self.assertNotIn("never show this note", result["html"])
        url = reverse("enterprise-workbench-customer-detail", args=[west.customer_id])
        self.assertIn(f'href="{url}?tab=profile&amp;sort=name"', notice)
        self.assertNotIn("edit=1", notice)
        self.assertEqual(self.directory(sort="name", version=result["version"]).status_code, 204)
        west.details["outreach"] = "stop"
        west.save()
        self.assertNotIn("客户休假", self.panel(sort="name", version=result["version"])["html"])

    def test_only_current_owner_and_verified_owner_can_see_notices(self):
        current = self.profile("Shared", display_name="Private label")
        self.profile("Shared", "2027-01-05", customer=current.customer, owner=self.other, display_name="Other label")
        reader = User.objects.create(username="directory-reader")
        for model, code in ((Customer, "view_customer"), (CustomerAlias, "view_customeralias")):
            content = ContentType.objects.get_for_model(model)
            reader.user_permissions.add(Permission.objects.get_or_create(
                codename=code, content_type=content, defaults={"name": code})[0])
        self.assertEqual(self.directory(verified=False).status_code, 302)
        html = self.panel(reader)["html"]
        for hidden in ("客户休假", "Private label", "Other label", "2027-01-05"):
            self.assertNotIn(hidden, html)
        mine, theirs = self.panel()["html"], self.panel(self.other)["html"]
        self.assertIn("客户休假", mine)
        self.assertIn("2027-01-02", mine.split("</aside>")[0])
        self.assertNotIn("2027-01-05", mine)
        self.assertIn("2027-01-05", theirs)
        self.assertNotIn("Private label", theirs)

    def test_pauses_and_pending_merged_stops_are_respected(self):
        self.profile("Archived", archived=True)
        self.profile("Blocked", status="blacklist")
        self.profile("Stopped", outreach="stop")
        self.profile("Interval", outreach_after="2027-01-03")
        self.profile("Empty", "")
        self.profile("No dates", None)
        self.profile("Unknown zone", timezone="")
        self.profile("Later", "2027-01-10")
        self.profile("Past", "2027-01-01")
        root = self.profile("Root")
        middle = Customer.objects.create(display_name="Middle", merged_into=root.customer)
        child = Customer.objects.create(display_name="Child", merged_into=middle)
        old = self.profile("Child", customer=child, archived=True, outreach="stop")
        self.profile("Middle", customer=middle)
        self.assertNotIn("客户休假", self.panel()["html"])
        root.details["reviewed_stops"] = [old.pk]
        root.save()
        self.assertIn("客户休假", self.panel()["html"])
        self.profile("New", customer=Customer.objects.create(display_name="New", merged_into=root.customer),
                     status="blacklist")
        self.assertNotIn("客户休假", self.panel()["html"])

    def test_existing_action_counts_and_directory_share_the_same_stop_check(self):
        profile = self.profile("Open")
        prediction = OwnerCustomerFollowupPrediction.objects.create(
            owner=self.owner, customer=profile.customer, predicted_on=self.now.date(), rule_id="fixture",
            rule_version="notice", result="recommended", inputs_hash="synthetic",
        )
        OwnerCustomerFollowupAction.objects.create(
            owner=self.owner, customer=profile.customer, prediction=prediction, suggestion="fixture",
            status="accepted", request_key="fixture", payload_digest="fixture",
        )
        counts = customer_followups.owner_open_followup_counts
        self.assertEqual(counts(self.owner, [profile.customer_id]), {profile.customer_id: 1})
        with patch.object(customer_followups, "paused_customers", wraps=customer_followups.paused_customers) as stops:
            self.assertIn("客户休假", self.panel()["html"])
            stops.assert_called_once_with(self.owner)
        old = Customer.objects.create(display_name="Old", merged_into=profile.customer)
        self.profile("Old", outreach="stop", customer=old)
        self.assertEqual(counts(self.owner, [profile.customer_id]), {profile.customer_id: 0})
        self.assertNotIn("客户休假", self.panel()["html"])

    def test_upcoming_is_bounded_sorted_and_read_only_across_pages(self):
        self.profile("A", "2027-01-09")
        with CaptureQueriesContext(connection) as small:
            self.assertIn("7 天后", self.panel()["html"])
        for i in range(26):
            self.profile(f"C{i}", "2027-01-07")
        for name, day in (("Z-late", "05"), ("Z-next", "03"), ("Z-active", "02")):
            self.profile(name, "2027-01-" + day)
        with CaptureQueriesContext(connection) as large:
            result = self.panel()
        self.assertEqual(len(large), len(small))
        self.assertFalse(any(q["sql"].lstrip().upper().startswith(("UPDATE", "DELETE", "INSERT")) for q in large))
        notice = result["html"].split("</aside>")[0]
        self.assertEqual(notice.count("tab=profile"), 3)
        self.assertLess(notice.index("Z-active"), notice.index("Z-next"))
        self.assertLess(notice.index("Z-next"), notice.index("Z-late"))
        self.assertEqual(result["count"], 30)
        self.assertNotIn("客户休假", self.panel(page=2)["html"])
        self.assertNotIn("客户休假", self.panel(status="archived")["html"])
