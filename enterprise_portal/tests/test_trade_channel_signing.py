from datetime import date, datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from enterprise_portal.models import TradeOrder, TradeStep
from enterprise_portal.trade_channels import channel_report


@override_settings(TIME_ZONE="Asia/Shanghai")
class ChannelSigningTests(TestCase):
    def test_first_followup_after_signing_does_not_move_acquisition_credit(self):
        owner = get_user_model().objects.create(username="channel-signing")
        start, end = date(2027, 2, 1), date(2027, 2, 15)

        def record(order, stamp, kind, **details):
            with patch("django.utils.timezone.now", return_value=datetime.fromisoformat(stamp + "+08:00")):
                TradeStep.objects.create(order=order, actor=owner, kind=kind, details=details)

        def report(channel, through=end):
            with self.assertNumQueries(1):
                return channel_report(owner, start, through, channel, spend=Decimal("240.01"))

        for currency in ("CNY", "USD", "JPY", "EUR"):
            order = TradeOrder.objects.create(owner=owner, number=currency, customer=f"Fixture-{currency}",
                                              currency=currency, due=end)
            if currency in ("CNY", "USD"):
                record(order, "2027-01-31T23:59:59", "lead", channel="展会")
            record(order, "2027-02-01T00:00:00", "contract", amount="500")
            if currency in ("JPY", "EUR"):
                record(order, "2027-02-15T23:59:59", "lead", stage="老客维护",
                       channel="展会" if currency == "JPY" else "老客户")

        prior = report("展会", date(2027, 2, 14))
        current = report("展会")
        self.assertEqual((prior["acquired"], prior["cost"]), (2, Decimal("120.01")))
        self.assertEqual((current["acquired"], current["cost"]), (2, Decimal("120.01")))
        # The inquiry cohort still follows the first logged contact, even for backfilled records.
        rows = {row["name"]: row for row in current["rows"]}
        self.assertEqual((rows["展会"]["inquiries"], rows["展会"]["converted"]), (1, 1))
        self.assertEqual(rows["未登记来源"]["new"], 2)
        existing = report("老客户")
        self.assertEqual((existing["acquired"], existing["cost"]), (0, None))
