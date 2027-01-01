"""Owner-private local closure dates on the existing customer forms."""
from django.contrib.auth.models import User
from django.urls import reverse

from enterprise_portal.models import OwnerCustomerProfile
from enterprise_portal.testing import EmailVerifiedTestCase
from workbench.models import Customer, CustomerAlias


class ContactBreakProfileTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("break-owner")
        self.client.force_login(self.owner)
        self.customer = Customer.objects.create(display_name="Synthetic partner")
        self.detail = reverse("enterprise-workbench-customer-detail", args=[self.customer.pk])
        self.new = reverse("enterprise-workbench-customers") + "?new=1"

    def save(self, revision, **fields):
        return self.client.post(self.detail, dict(operation="save_profile", status="active", revision=revision, **fields))

    def profile(self):
        return OwnerCustomerProfile.objects.get(owner=self.owner, customer=self.customer)

    def test_create_canonical_dates_visible_only_in_own_profile(self):
        page = self.client.get(self.new)
        self.assertContains(page, 'name="contact_breaks"')
        self.assertContains(page, "客户休假日期")
        self.assertContains(page, "2027-07-10..2027-07-31")
        form = page.context["profile_form"]
        keys = list(form.fields)
        self.assertEqual(keys[keys.index("contact_days") + 1], "contact_breaks")
        self.assertEqual(form.fields["contact_breaks"].max_length, 1000)
        data = dict(operation="create_customer", display_name="Synthetic second", status="active",
                    timezone="Europe/London", contact_breaks="2031-02-01，2031-03-08..2031-03-11\n2031-05-01")
        created = self.client.post(self.new, data)
        self.assertEqual(created.status_code, 302)
        customer = CustomerAlias.objects.get(raw_text=data["display_name"]).customer
        profile = OwnerCustomerProfile.objects.get(owner=self.owner, customer=customer)
        canonical = "2031-02-01\n2031-03-08..2031-03-11\n2031-05-01"
        self.assertEqual(profile.details["contact_breaks"], canonical)
        self.assertEqual(profile.details["timezone"], "Europe/London")
        self.assertContains(self.client.get(created.url, {"tab": "profile"}), "2031-03-08..2031-03-11")
        edit = self.client.get(created.url, {"tab": "profile", "edit": "1"})
        self.assertEqual(edit.context["profile_form"]["contact_breaks"].value(), canonical)
        self.client.force_login(User.objects.create_superuser("break-peer"))
        self.assertNotContains(self.client.get(created.url, {"tab": "profile", "edit": "1"}), "2031-03-08")
        self.assertFalse(OwnerCustomerProfile.objects.exclude(owner=self.owner).exists())

    def test_old_save_and_bad_retry_preserve_schedule_until_explicitly_cleared(self):
        dates = "2031-05-02\n2031-06-04"
        self.assertEqual(self.save(0, timezone="Asia/Tokyo", contact_days="134", local_time="08:15",
                                   contact_breaks=dates.replace("\n", ","), outreach="stop").status_code, 302)
        schedule = dict(timezone="Asia/Tokyo", contact_breaks=dates, contact_days="134", local_time="08:15")
        self.assertEqual(self.save(1, notes="Legacy edit").status_code, 302)
        saved = self.profile().details
        self.assertEqual({k: saved[k] for k in schedule}, schedule)
        retry = self.save(2, main_email="invalid")
        self.assertEqual(retry.status_code, 400)
        for key, value in schedule.items():
            self.assertEqual(retry.context["profile_form"][key].value(), value)
        self.assertEqual(self.save(2, contact_breaks="2031-08-01").status_code, 302)
        self.assertEqual(self.profile().details["timezone"], "Asia/Tokyo")
        self.assertEqual(self.save(2, contact_breaks="").status_code, 409)
        self.assertEqual(self.profile().details["contact_breaks"], "2031-08-01")
        self.assertEqual(self.save(3, contact_breaks="").status_code, 302)
        saved = self.profile().details
        self.assertEqual(saved["contact_breaks"], "")
        self.assertEqual(saved["timezone"], "Asia/Tokyo")
        self.assertEqual(saved["outreach"], "stop")

    def test_invalid_or_ambiguous_changes_leave_existing_profile_untouched(self):
        self.assertEqual(self.save(0, timezone="Europe/London", contact_breaks="2031-04-20").status_code, 302)
        original = self.profile()
        for fields in ({"timezone": ""}, {"timezone": "CST"}, {"timezone": "Missing/City"},
                       {"contact_breaks": "2031-02-29"}, {"contact_breaks": "2031-04-20..2031-04-01"},
                       {"contact_breaks": "，；"}, {"contact_breaks": "2031-01-01," * 91},
                       {"contact_breaks": ["2031-01-05", ""]}, {"timezone": ["Asia/Tokyo", ""]}):
            with self.subTest(fields=fields):
                response = self.save(1, **fields)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(self.profile().details, original.details)
                self.assertEqual(self.profile().revision, original.revision)
        self.assertEqual(self.save(1, contact_breaks="", timezone="").status_code, 302)
        self.assertEqual(self.profile().details["timezone"], "")

    def test_zone_required_only_with_dates(self):
        data = dict(operation="create_customer", display_name="Synthetic missing zone", status="active",
                    contact_breaks="2030-11-10")
        for zone in ("", "CST", "Missing/City"):
            response = self.client.post(self.new, dict(data, timezone=zone))
            self.assertEqual(response.status_code, 200)
            self.assertIn("timezone", response.context["profile_form"].errors)
        self.assertFalse(CustomerAlias.objects.filter(raw_text=data["display_name"]).exists())
        self.assertFalse(OwnerCustomerProfile.objects.exists())
        self.assertEqual(self.save(0, timezone="CST").status_code, 302)
        self.assertEqual(self.profile().details["timezone"], "CST")
        self.assertEqual(self.save(1, timezone="UTC", contact_breaks="2032-02-29").status_code, 302)
        self.assertEqual(self.profile().details["contact_breaks"], "2032-02-29")
