"""Synthetic transport at the established reader boundary. No public requests."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from urllib.parse import urlsplit

from django.contrib.auth.models import Group, User
from django.urls import reverse
from django.utils import timezone

from enterprise_portal.models import RetailObservation, TradeStep
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase
from . import test_retail_public_prices as fixture


A = "https://shop.example.org/products/a"
B = "https://second.example.org/products/b"
C = "https://shop.example.org/products/c"


def line(url, store="East", market="UK", count="2", unit="roll"):
    return "\t".join((market, store, unit, count, url))


class ComparisonTests(EmailVerifiedTestCase):
    setUpTestData = classmethod(fixture.RetailPublicPriceTests.setUpTestData.__func__)

    def setUp(self):
        super().setUp()
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-trade-operations") + "?report=retail"
        self.page = self.client.get(self.url)
        self.token = self.client.cookies["csrftoken"].value
        self.replies = {}
        self.dns = self.enterContext(patch.object(fixture.reader, "_resolve_public",
                                                  side_effect=lambda host, seconds: "fixture-" + host))
        self.fetch = self.enterContext(patch.object(fixture.reader, "_pinned_https_get", side_effect=self.transport))
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("No live DNS")))

    def transport(self, url, host, pin, timeout, cap, deadline):
        self.assertEqual(host, urlsplit(url).hostname)
        self.assertEqual(pin, "fixture-" + host)
        self.assertLessEqual(cap, 1024 * 1024)
        return self.replies.get(url, (200, {"content-type": "text/html"}, fixture.html(fixture.product()), url))

    def batch(self, *rows, **changes):
        data = {"action":"read_stores", "web-stores":"\n".join(rows),
                "web-confirm":"on", "csrfmiddlewaretoken":self.token}
        return self.client.post(self.url, data | changes)

    def test_attributed_preview_confirm_next_day_and_chart(self):
        self.assertContains(self.page, 'value="read_stores"')
        today = timezone.localdate()
        rows = [line(A), line(B, "West", "US", "4"), line(C, "Third", "UK", "1", "box")]
        for offset, price in ((1,"12"),(0,"18")):
            self.replies[A] = (200, {"content-type":"text/html"}, fixture.html(fixture.product(price=price)), A)
            with patch("django.utils.timezone.localdate", return_value=today-timedelta(days=offset)):
                page = self.batch(*rows)
                self.assertContains(page,"US · West")
                self.assertContains(page,"UK · Third")
                self.assertContains(page,"USD 3.125 / roll")
                self.assertEqual([(r.market, r.store, r.source, r.unit, r.amount) for r in page.context["price_preview"]],
                                 [("UK","East",A,"roll",2),("US","West",B,"roll",4),("UK","Third",C,"box",1)])
                self.assertEqual(RetailObservation.objects.count(), 3*(1-offset))
                save = dict(action="commit", rows=page.context["retail_form"]["rows"].value(), csrfmiddlewaretoken=self.token)
                self.client.post(self.url, save)
                self.assertEqual(RetailObservation.objects.count(), 3*(1-offset))
                self.assertEqual(self.client.post(self.url, dict(save,checked="on")).status_code,302)
                self.assertContains(self.client.post(self.url, dict(save,checked="on")), "同日同款")
                self.assertEqual(self.fetch.call_count, 3*(2-offset))
                self.assertEqual(self.dns.call_count, 2*(2-offset))
                self.assertEqual(len({call.args[-1] for call in self.fetch.call_args_list[-3:]}), 1)
        self.assertFalse(TradeStep.objects.exists())
        self.assertEqual(RetailObservation.objects.filter(owner=self.owner).count(),6)
        record = RetailObservation.objects.filter(store="East").latest("day")
        page = self.client.get(self.url + f"&series={record.pk}")
        self.assertContains(page,"<polyline")
        self.assertContains(page,"50.00%")
        self.assertContains(page,A)
        self.assertNotContains(page,B)
        self.assertEqual([r.rate for r in page.context["trend"]["samples"]],[Decimal("6"),Decimal("9")])
        self.assertEqual(len(page.context["prices"]),2)
        self.assertContains(self.batch(*rows),"同日同款")
        self.assertFalse(RetailObservation.objects.exclude(owner=self.owner).exists())
        self.assertNotContains(self.client.get(self.url.replace("retail","styles")),A)

    def test_no_mixed_commands_unconfirmed_or_invalid_rows(self):
        for changes in ({"web-confirm":""},{"web-confirm":"yes"},{"web-confirm":["on","on"]},
                        {"web-urls":A},{"action":["read_stores","commit"]},{"checked":"on"},
                        {"web-stores":[line(A),line(B)]},{"csrfmiddlewaretoken":""}):
            response = self.batch(line(A),**changes)
            self.assertNotIn("price_preview",response.context or {})
        for bad in (line(A), line(B,store="未知"),line(B,market="-"),line(B,unit="无单位"),
                    line(B,count="0"), line(B+"?private-marker=1"), "bad\trow"):
            page = self.batch(line(A),bad)
            self.assertNotContains(page,"private-marker")
            self.assertNotIn("price_preview",page.context)
        self.assertContains(self.batch(*(line(A+str(i)) for i in range(6))),"最多 5")
        self.dns.assert_not_called()
        self.fetch.assert_not_called()

    def test_budget_and_cross_site_duplicate_identity(self):
        page = self.batch(*(line(A+str(i),store="Store"+str(i)) for i in range(5)))
        self.assertEqual(len(page.context["price_preview"]),5)
        self.assertEqual(self.fetch.call_count,5)
        self.assertEqual(self.dns.call_count,1)
        page = self.batch(line(A),line(B))
        self.assertContains(page,"同日同款")
        self.assertNotIn("price_preview",page.context)
        self.assertFalse(RetailObservation.objects.exists())

    def test_stop_applies_to_remaining_sites_and_partial_results_keep_identity(self):
        later = "https://third.example.org/item"
        for code in (401,403,429,503):
            self.fetch.reset_mock()
            self.replies[B] = (code,{},b"unpublished",B)
            page = self.batch(line(A),line(B,"West"),line(later,"Last"))
            self.assertContains(page,"第 2 行遇到访问限制")
            self.assertNotContains(page,"unpublished")
            self.assertEqual([c.args[0] for c in self.fetch.call_args_list],[A,B])
            self.assertEqual([r.source for r in page.context["price_preview"]],[A])
        self.assertFalse(RetailObservation.objects.exists())

    def test_refused_redirect_and_out_of_stock_never_fabricate_a_row(self):
        self.replies[A]=(302,{"location":B},b"",A)
        self.replies[C]=(200,{"content-type":"text/html"},fixture.html(fixture.product(availability="OutOfStock")),C)
        page=self.batch(line(A),line(B,"West"),line(C,"Third"))
        self.assertContains(page,"第 1 行拒绝重定向")
        self.assertContains(page,"第 3 行")
        self.assertEqual([(r.store,r.source) for r in page.context["price_preview"]],[("West",B)])
        self.assertEqual(self.fetch.call_count,3)

    def test_role_change_stops_the_entire_read(self):
        self.owner.groups.add(Group.objects.get(name="工厂登记员"))
        self.assertIn(self.batch(line(A),line(B,"West")).status_code,(302,403))
        self.fetch.assert_not_called()
        self.dns.assert_not_called()

    def test_public_resolution_failure_stops_all_groups(self):
        self.dns.side_effect = fixture.reader.SitemapFailure("site_not_public")
        page = self.batch(line(A),line(B,"West"))
        self.assertContains(page,"无法确认公开地址")
        self.assertNotIn("price_preview",page.context)
        self.dns.assert_called_once()
        self.fetch.assert_not_called()

    def test_offers_already_saved_are_skipped_and_other_owners_are_separate(self):
        first = self.batch(line(A))
        self.assertEqual(self.client.post(self.url, dict(
            action="commit", checked="on", rows=first.context["retail_form"]["rows"].value(),
            csrfmiddlewaretoken=self.token)).status_code, 302)
        page = self.batch(line(A),line(B,"West"))
        self.assertContains(page,"第 1 行已有同日同款记录")
        self.assertEqual([r.source for r in page.context["price_preview"]], [B])
        other = User.objects.create_user("fixture-peer",email="peer@example.invalid")
        other.groups.add(Group.objects.get(name="企业老板"))
        self.client.force_login(other)
        self.assertNotContains(self.client.get(self.url),A)
        self.token = self.client.cookies["csrftoken"].value
        page = self.batch(line(A),line(B,"West"))
        self.assertEqual([r.source for r in page.context["price_preview"]], [A,B])
        self.assertEqual(RetailObservation.objects.count(),1)
        self.assertFalse(RetailObservation.objects.filter(owner=other).exists())

    def test_permission_and_route_are_explicit_per_request(self):
        payload = {"action":"read_stores","web-stores":line(A),"web-confirm":"on",
                   "csrfmiddlewaretoken":self.token}
        self.assertEqual(self.client.post(self.url+"&series=1",payload).status_code,400)
        self.assertEqual(self.client.post(self.url,payload,HTTP_SEC_FETCH_SITE="cross-site").status_code,403)
        self.assertEqual(self.client.post(self.url,dict(payload, action="commit")).status_code,400)
        self.assertEqual(self.client.get(self.url+"&action=read_stores").status_code,200)
        self.dns.assert_not_called()
        self.fetch.assert_not_called()
