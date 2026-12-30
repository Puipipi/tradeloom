"""A tagged receipt and the daily report should display the same yield."""
from types import SimpleNamespace
from unittest import TestCase

from enterprise_portal.trade_logic import percent
from enterprise_portal.trade_report_materials import batch_lines


class MaterialBatchYieldTests(TestCase):
    def test_decimal_midpoints_match_daily_yield_in_both_directions(self):
        snapshot = {"plans": {"3": SimpleNamespace(details={"process": "cut", "sequence": 1})}}
        part = dict(material="M", unit="yd", lot="L", receipt="4", used="2000", waste="0")
        for good, bad, expected in [(1987, 13, "99.4%"), (1989, 11, "99.4%"), (19, 1, "95.0%")]:
            with self.subTest(good=good, bad=bad):
                row = SimpleNamespace(pk=8, details=dict(
                    plan="3", good=good, bad=bad, usage_checked=True, usage_rows=[part]))
                daily = percent(good, good + bad)
                self.assertEqual(daily, expected)
                line, = batch_lines(snapshot, [row], [], None, {}, SimpleNamespace(pk=1))
                self.assertIn(f"合格率 {daily} ·", line)
