from datetime import date

from django.contrib.auth.models import User
from django.urls import reverse

from enterprise_portal.models import RetailObservation
from enterprise_portal.testing import EmailVerifiedTestCase


class RetailSeriesInputTests(EmailVerifiedTestCase):
    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_superuser("retail-series", email="series@example.test")
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-trade-operations") + "?report=retail"

    @staticmethod
    def line(day, amount=2, price=10, store="甲店", currency="USD", unit="卷", source="价签"):
        return f"2025-01-{day:02d},美国,{store},S1,25mm,{currency},{unit},{amount},{price},{source}"

    def post(self, *lines, action="commit"):
        return self.client.post(self.url, dict(rows="\n".join(lines), action=action, checked="on"))

    def test_retail_pack_changes_use_unit_price_and_series_identity(self):
        lines = [
            self.line(8, 5, 20), self.line(3, 4, 20, currency="usd"), self.line(1),
            self.line(3, currency="EUR"), self.line(3, store="甲店二店"), self.line(3, unit="米"),
        ]
        preview = self.post(*lines, action="preview")
        self.assertEqual([r.rate for r in preview.context["price_preview"]], [4, 5, 5, 5, 5, 5])
        self.assertFalse(RetailObservation.objects.exists())
        self.assertEqual(self.post(*lines).status_code, 302)
        history = self.client.get(self.url).context["prices"]
        self.assertFalse(any(r.previous for r in history))
        self.assertEqual([r.day.day for r in history if getattr(r, "series_break", None)], [8, 3])
        chart = self.client.get(self.url + f"&series={history[0].pk}").context["trend"]
        self.assertEqual([(r.day.day, r.rate) for r in chart["samples"]], [(1, 5), (3, 5), (8, 4)])
        self.assertEqual(chart["segments"], [])

    def test_pack_boundary_resumes_only_with_the_next_matching_day(self):
        self.assertEqual(self.post(self.line(1), self.line(2, 4, 20), self.line(3, 4, 16)).status_code, 302)
        first = RetailObservation.objects.earliest("day")
        page = self.client.get(self.url + f"&series={first.pk}")
        self.assertEqual(page.context["trend"]["segments"], ["360.000,8.000 712.000,40.000"])
        self.assertEqual([r.percent if r.previous else None for r in page.context["prices"]], [-20, None, None])
        self.assertContains(page, "包装数量变化，暂不比较")

    def test_retail_same_day_repack_is_a_duplicate_only_for_same_owner(self):
        original = self.line(1)
        repack = self.line(1, 3, 12, store=" 甲店 ", currency="usd", source="另一个价签")
        self.assertContains(self.post(original, repack), "同款同日重复")
        self.assertFalse(RetailObservation.objects.exists())
        self.assertEqual(self.post(original).status_code, 302)
        row = RetailObservation.objects.get()
        self.assertContains(self.post(self.line(2), repack), "本批未写入")
        self.assertEqual(RetailObservation.objects.get().price, 10)
        self.client.force_login(User.objects.create_superuser("retail-other", email="other@example.test"))
        self.assertEqual(self.post(repack).status_code, 302)
        self.assertEqual(self.client.get(self.url + f"&series={row.pk}").status_code, 404)
        self.assertIsNone(self.client.get(self.url).context["prices"][0].previous)

    def test_retail_missing_seller_or_unit_blocks_entire_import(self):
        for field, value in (("unit", " "), ("unit", "—"), ("unit", "N/A"), ("store", "未知"), ("store", "-")):
            with self.subTest(field=field, value=value):
                response = self.post(self.line(1), self.line(2, **{field: value}))
                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context["retail_form"].has_error("rows"))
                self.assertFalse(RetailObservation.objects.exists())

    def test_retail_legacy_unknowns_do_not_form_a_price_series(self):
        for store, unit in (("甲店", ""), ("甲店", "—"), ("未知", "卷")):
            for day in (1, 2):
                row = RetailObservation.objects.create(
                    owner=self.owner, day=date(2025, 1, day), market="美国", store=store,
                    item="S1", spec="25mm", currency="USD", unit=unit, amount=2, price=10 * day, source="价签",
                )
            with self.subTest(store=store, unit=unit):
                detail = self.client.get(self.url + f"&series={row.pk}")
                self.assertFalse(bool(detail.context.get("trend")))
                self.assertContains(detail, "待核实")
                self.assertContains(detail, "暂不比较")
                self.assertNotContains(detail, "首次记录")
                self.assertNotContains(detail, "看同款历史")
                self.assertNotContains(detail, "待核实 /")
        history = self.client.get(self.url).context["prices"]
        self.assertEqual(len(history), 6)
        self.assertFalse(any(r.previous for r in history))
        self.assertEqual(RetailObservation.objects.count(), 6)
