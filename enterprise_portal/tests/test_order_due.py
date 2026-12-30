from django.test import SimpleTestCase

from enterprise_portal.trade_forms import NewOrder, QuotedOrder


class OrderDueTests(SimpleTestCase):
    def test_required_delivery_date_matches_server_limits_without_a_default(self):
        for form in (NewOrder, QuotedOrder):
            with self.subTest(form=form.__name__):
                field = form()["due"]
                self.assertIsNone(field.value())
                self.assertIn('type="date"', str(field))
                self.assertIn('min="2000-01-01"', str(field))
                self.assertIn('max="2100-12-31"', str(field))
                self.assertIn("required", str(field))
                for value in ("", "1999-12-31", "2027-02-29", "2101-01-01"):
                    self.assertIn("due", form({"due": value}).errors)
                for value in ("2000-01-01", "2028-02-29", "2100-12-31"):
                    self.assertNotIn("due", form({"due": value}).errors)
