"""Owner retail URL intake. All DNS and transport results here are synthetic."""
import json
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch, sentinel

from django.contrib.auth.models import Group, User
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, SimpleTestCase
from django.urls import reverse
from django.utils import timezone

from enterprise_portal import owner_sitemap_monitor as reader
from enterprise_portal import retail_pages
from enterprise_portal.models import RetailObservation
from enterprise_portal.testing import EmailVerifiedClient, EmailVerifiedTestCase


SHOP = "https://shop.example.org/products/"


def product(sku="A", price="12.50", **extra):
    offer = {"@type": "Offer", "price": price, "priceCurrency": "USD", **extra}
    return {"@type": "Product", "sku": sku, "name": "Sample, blue", "offers": offer}


def html(*items):
    return ('<html><script>unusedScript()</script><script type="application/ld+json">'
            + json.dumps(items) + '</script><a href="/more">more</a></html>').encode()


class RetailPublicPriceTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        cls.owner = User.objects.create_user("price-owner", email="price@example.invalid")
        cls.owner.groups.add(Group.objects.get(name="企业老板"))

    def setUp(self):
        super().setUp()
        self.client = EmailVerifiedClient(enforce_csrf_checks=True)
        self.client.force_login(self.owner)
        self.url = reverse("enterprise-trade-operations") + "?report=retail"
        self.page = self.client.get(self.url)
        self.token = self.client.cookies["csrftoken"].value
        self.data = {"action": "read_urls", "web-market": "X", "web-store": "Fixture",
                     "web-count": "2", "web-unit": "roll", "web-allow": "on",
                     "web-urls": SHOP + "a", "csrfmiddlewaretoken": self.token}
        self.replies = {}
        self.dns = self.enterContext(patch.object(reader, "_resolve_public", return_value=sentinel.pin))
        self.fetch = self.enterContext(patch.object(reader, "_pinned_https_get", side_effect=self.transport))
        self.enterContext(patch("socket.getaddrinfo", side_effect=AssertionError("No live DNS")))

    def transport(self, url, host, pin, timeout, cap, deadline):
        self.assertEqual(host, "shop.example.org")
        self.assertIs(pin, sentinel.pin)
        self.assertTrue(0 < timeout <= reader.MAX_REQUEST_SECONDS)
        self.assertLessEqual(cap, 1024 * 1024)
        return self.replies.get(url, (200, {"content-type": "text/html"}, html(product()), url))

    def read(self, *urls, **changes):
        data = {**self.data, **changes}
        if urls:
            data["web-urls"] = "\n".join(urls)
        return self.client.post(self.url, data)

    def test_preview_then_confirm_replays_without_refetch_or_duplicate(self):
        self.assertContains(self.page, 'value="read_urls"')
        self.assertContains(self.page, 'name="web-allow"')
        a, b, c = (SHOP + x for x in "abc")
        self.replies[b] = (404, {}, b"private-message", b)
        self.replies[c] = (200, {"content-type": "text/html; charset=UTF-8"}, html(product("C", "9.00")), c)
        page = self.read(a, b, c, a)
        self.assertContains(page, "HTTP 404")
        self.assertContains(page, "网址重复")
        self.assertNotContains(page, "private-message")
        self.assertNotContains(page, "unusedScript")
        self.assertContains(page, "USD 6.25 / roll")
        self.assertContains(page, timezone.localdate().isoformat())
        self.assertEqual([(r.item, r.source) for r in page.context["price_preview"]], [("A", a), ("C", c)])
        self.assertFalse(RetailObservation.objects.exists())
        rows = page.context["retail_form"]["rows"].value()
        save = dict(rows=rows, action="commit", csrfmiddlewaretoken=self.token)
        self.client.post(self.url, save)
        self.assertFalse(RetailObservation.objects.exists())
        self.assertEqual(self.client.post(self.url, dict(save, checked="on")).status_code, 302)
        self.assertContains(self.client.post(self.url, dict(save, checked="on")), "同日同款")
        self.assertEqual([x.args[0] for x in self.fetch.call_args_list], [a, b, c])
        self.dns.assert_called_once()
        self.assertEqual(set(RetailObservation.objects.filter(owner=self.owner).values_list("source", flat=True)), {a, c})
        self.assertContains(self.read(a), "同日同款")
        other = User.objects.create_user("other-prices", email="other@example.invalid")
        other.groups.add(Group.objects.get(name="企业老板"))
        self.client.force_login(other)
        self.client.get(self.url)
        self.data["csrfmiddlewaretoken"] = self.client.cookies["csrftoken"].value
        self.assertEqual(len(self.read(a).context["price_preview"]), 1)
        self.assertFalse(RetailObservation.objects.filter(owner=other).exists())

    def _confirm_validity_rows(self, preview):
        if preview.context.get("from_pages"):
            rows = preview.context["retail_form"]["rows"].value()
            preview = self.client.post(self.url, dict(action="preview", csrfmiddlewaretoken=self.token, rows=rows))
        self.assertTrue(preview.context["price_preview"])
        self.assertFalse(RetailObservation.objects.exists())
        rows = preview.context["retail_form"]["rows"].value()
        save = dict(action="commit", checked="on", rows=rows, csrfmiddlewaretoken=self.token)
        self.assertEqual(self.client.post(self.url, save).status_code, 302)
        return list(RetailObservation.objects.order_by("item").values_list("item", "day"))

    def test_validity_public_requires_all_three_inclusive_dates_before_save(self):
        day = timezone.localdate()
        past, today, future = ((day + timedelta(days=n)).isoformat() for n in (-1, 0, 1))
        for item in (product("Future", validFrom=future), product("Past", validThrough=past),
                     product("Price", validThrough=future, priceValidUntil=past),
                     product("Offer", validThrough=past, priceValidUntil=future),
                     product("Current", validFrom=today, validThrough=today, priceValidUntil=today)):
            url = SHOP + item["sku"]
            self.replies[url] = (200, {"content-type": "text/html"}, html(item), url)
        page = self.read(*self.replies)
        saved = self._confirm_validity_rows(page)
        self.assertEqual(saved, [("Current", day)])
        self.assertEqual([row.item for row in page.context["price_preview"]], ["Current"])
        self.assertContains(page, "查看时尚未生效")
        self.assertContains(page, "查看时已过期", count=3)
        self.assertEqual(self.fetch.call_count, 5)

    def test_validity_saved_files_compare_with_the_historical_observation(self):
        day = date(2024, 2, 29)
        items = [product("Later", validFrom="2024-03-01"), product("Earlier", validThrough="2024-02-28"),
                 product("Unavailable", availability="https://schema.org/OutOfStock"),
                 product("Historical", validFrom="2024-02-29", validThrough="2024-02-29",
                         priceValidUntil="2024-02-29")]
        files = [SimpleUploadedFile("saved.json", json.dumps(items).encode()),
                 SimpleUploadedFile("saved.html", html(product("Expired", validThrough="2023-01-01"),
                                                      product("Open", validFrom="2020-01-01")))]
        data = dict(action="read", pages=files, observed=day.isoformat(), market="X", store="Fixture",
                    count="1", unit="roll", csrfmiddlewaretoken=self.token)
        extracted = self.client.post(self.url, data)
        self.assertEqual(self._confirm_validity_rows(extracted), [("Historical", day), ("Open", day)])
        self.assertContains(extracted, "查看时尚未生效")
        self.assertContains(extracted, "查看时已过期", count=2)
        self.assertContains(extracted, "标明缺货")
        self.dns.assert_not_called()
        self.fetch.assert_not_called()

    @timezone.override("Asia/Shanghai")
    def test_validity_timestamps_must_cover_the_whole_observed_day(self):
        # 2024-03-15 in the observation zone begins at 16:00 UTC on the 14th.
        items = [product("Whole", validFrom="2024-03-14T16:00:00Z", validThrough="2024-03-16T00:00:00+08:00"),
                 product("StartsMidday", validFrom="2024-03-14T23:00:00-05:00"),
                 product("EndsEarly", validThrough="2024-03-16T00:00:00+09:00"),
                 product("Past", validThrough="2024-03-14T15:59:59Z"),
                 product("Future", validFrom="2024-03-15T16:00:00Z")]
        data = dict(action="read", pages=SimpleUploadedFile("offers.jsonld", json.dumps(items).encode()),
                    observed="2024-03-15", market="X", store="Fixture", count="1", unit="roll",
                    csrfmiddlewaretoken=self.token)
        page = self.client.post(self.url, data)
        self.assertEqual(self._confirm_validity_rows(page), [("Whole", date(2024, 3, 15))])
        self.assertContains(page, "请人工核对", count=2)
        self.fetch.assert_not_called()

    @timezone.override("America/New_York")
    def test_validity_public_fall_back_day_needs_all_25_hours(self):
        day = date(2024, 11, 3)
        for sku, end in (("Short", "2024-11-04T04:00:00Z"), ("Whole", "2024-11-04T05:00:00Z")):
            url = SHOP + sku
            body = html(product(sku, validFrom="2024-11-03T04:00:00Z", validThrough=end))
            self.replies[url] = (200, {"content-type": "text/html"}, body, url)
        with patch.object(timezone, "localdate", return_value=day):
            page = self.read(*self.replies)
            self.assertEqual(self._confirm_validity_rows(page), [("Whole", day)])
        self.assertContains(page, "请人工核对", count=1)
        self.assertEqual(self.fetch.call_count, 2)

    @timezone.override("America/Havana")
    def test_validity_second_midnight_does_not_cover_the_first_hour(self):
        meta = dict(observed=date(2024, 11, 3), market="X", store="Fixture", count=Decimal(1), unit="roll")
        # Both instants display as 00:00 when the clock repeats the first hour.
        first = product(validFrom="2024-11-03T04:00:00Z")
        second = product(validFrom="2024-11-03T05:00:00Z")
        self.assertEqual(retail_pages.offer_row(first, meta, "sample.json")[0], "2024-11-03")
        with self.assertRaisesMessage(ValueError, "请人工核对"):
            retail_pages.offer_row(second, meta, "sample.json")

    def test_validity_ambiguous_fields_are_withheld_per_offer(self):
        for i, attrs in enumerate(({"validFrom": "2024-01-01T12:00:00"}, {"validThrough": "2099-03-01T12:00:00-00:00"},
                                   {"validThrough": "2099-12-31T00:00:00+08:60"}, {"validFrom": ["2024-01-01"]},
                                   {"priceValidUntil": None}, {"validFrom": "2024-02-30"},
                                   {"priceValidUntil": "2099-01-01T00:00:00Z"})):
            with self.subTest(fields=attrs):
                url = SHOP + str(i)
                self.replies[url] = (200, {"content-type": "text/html"}, html(product(**attrs)), url)
                page = self.read(url)
                self.assertFalse(page.context.get("price_preview"))
                self.assertContains(page, "有效期不明确")
        self.assertFalse(RetailObservation.objects.exists())

    def test_validity_duplicate_variant_or_offer_fields_exclude_only_that_product(self):
        raw = json.dumps(product("Bad"))
        invalid = [
            raw.replace('"sku": "Bad"', '"sku": "Other", "sku": "Bad"'),
            raw.replace('"price": "12.50"', '"price": "3", "price": "12.50"'),
            raw.replace('"priceCurrency": "USD"', '"priceCurrency": "EUR", "priceCurrency": "USD"'),
            raw.replace('"offers":', '"offers": {}, "offers":'),
            raw.replace('"name":', '"color": "red", "color": "blue", "name":'),
        ]
        group = '{"@type": "ProductGroup", "hasVariant": [' + ",".join(invalid + [json.dumps(product("Good"))]) + ']}'
        day = date(2024, 2, 29)
        page = self.client.post(self.url, dict(
            action="read", observed=day.isoformat(), market="X", store="Fixture", count="1", unit="roll",
            pages=SimpleUploadedFile("variants.json", group.encode()), csrfmiddlewaretoken=self.token))
        self.assertContains(page, "商品或报价字段重复", count=len(invalid))
        self.assertEqual(self._confirm_validity_rows(page), [("Good", day)])
        self.dns.assert_not_called()
        self.fetch.assert_not_called()

    def test_validity_duplicate_bounds_do_not_take_the_last_value(self):
        raw = json.dumps(product("Duplicate", validFrom="2099-01-01")).replace(
            '"2099-01-01"', '"2099-01-01", "validFrom": "2020-01-01"')
        url = SHOP + "repeated"
        self.replies[url] = (200, {"content-type": "text/html"},
                             ('<script type="application/ld+json">' + raw + '</script>').encode(), url)
        page = self.read(url)
        self.assertFalse(page.context.get("price_preview"))
        self.assertContains(page, "有效期不明确")
        self.assertFalse(RetailObservation.objects.exists())

    def test_no_implicit_read_or_mixed_command(self):
        self.client.get(self.url + "&web-urls=ignored")
        self.assertContains(self.read(**{"web-allow": ""}), "确认有权")
        self.assertContains(self.read(*[SHOP + str(i) for i in range(6)]), "最多 5")
        self.read(**{"web-unit": "未知"})
        for changes in ({"action": ["read_urls", "commit"]}, {"web-allow": ["off", "on"]},
                        {"rows": "mixed"}, {"action": "commit", "checked": "on"}):
            self.assertEqual(self.read(**changes).status_code, 400)
        self.assertEqual(self.read(csrfmiddlewaretoken="").status_code, 403)
        self.assertEqual(self.client.post(self.url, self.data, HTTP_SEC_FETCH_SITE="cross-site").status_code, 403)
        unverified = Client()
        unverified.force_login(self.owner)
        self.assertIn(unverified.post(self.url, self.data).status_code, (302, 403))
        self.owner.groups.add(Group.objects.get(name="工厂登记员"))
        self.assertIn(self.read().status_code, (302, 403))
        self.dns.assert_not_called()
        self.fetch.assert_not_called()
        self.assertFalse(RetailObservation.objects.exists())

    def test_invalid_addresses_do_not_reach_dns_or_echo_private_input(self):
        for url in ("http://shop.example.org/product", "https://127.0.0.1/product",
                    "https://private-marker@shop.example.org/product", SHOP + "a?private-marker=1",
                    SHOP + "a#private-marker", SHOP + "../account", SHOP + "%2fcheckout",
                    "https://shop.example.org:444/product", "https://shop.example.org/login/a"):
            with self.subTest(url=url):
                page = self.read(url)
                self.assertContains(page, "网址未读取")
                self.assertNotContains(page, "private-marker")
        self.dns.assert_not_called()
        self.fetch.assert_not_called()

    def test_reject_redirect_oversize_and_ambiguous_products_per_page(self):
        a, b, c, d, e = (SHOP + x for x in "abcde")
        headers = {"content-type": "text/html"}
        self.replies = {
            a: (302, {"location": SHOP + "other"}, b"", a),
            b: (200, headers, html(product()), SHOP + "other"),
            c: (200, headers, html(product("C"), product("E")), c),
            d: (200, headers, b"x" * (1024 * 1024 + 1), d),
            e: (200, headers, html(product("E", priceValidUntil="2000-01-01")), e),
        }
        page = self.read(a, b, c, d, e)
        for reason in ("重定向", "多个商品", "读取上限", "已过期"):
            self.assertContains(page, reason)
        self.assertEqual([x.args[0] for x in self.fetch.call_args_list], [a, b, c, d, e])
        self.assertNotIn("price_preview", page.context)
        self.assertFalse(RetailObservation.objects.exists())

    def test_access_challenge_stops_remaining_requests_and_keeps_good_rows(self):
        a, b, c = (SHOP + x for x in "abc")
        for code, headers, body in (
            (429, {}, b""), (403, {}, b""), (200, {"cf-mitigated": "challenge"}, html(product())),
            (200, {"content-type": "text/html"}, b"<title>Just a moment</title><p>Checking your browser</p>"),
        ):
            self.fetch.reset_mock()
            self.replies[b] = (code, headers, body, b)
            page = self.read(a, b, c)
            self.assertContains(page, "停止本批")
            self.assertEqual([x.args[0] for x in self.fetch.call_args_list], [a, b])
            self.assertEqual(len(page.context["price_preview"]), 1)

    def test_no_guess_for_duplicate_offers_or_mixed_stores(self):
        a, b, c = (SHOP + x for x in "abc")
        self.replies[b] = (200, {"content-type": "text/html"}, html(product("A", "11")), b)
        page = self.read(a, b, "https://another.example.org/item")
        self.assertContains(page, "同日同款")
        self.assertContains(page, "不同域名")
        self.assertNotIn("price_preview", page.context)
        self.assertEqual([x.args[0] for x in self.fetch.call_args_list], [a, b])
        self.dns.side_effect = reader.SitemapFailure("site_not_public")
        self.assertContains(self.read(c), "无法确认公开地址")
        self.assertEqual(self.fetch.call_count, 2)
        self.assertFalse(RetailObservation.objects.exists())

    def test_different_product_reference_and_script_text_are_never_followed(self):
        a, b, c = (SHOP + x for x in "abc")
        headers = {"content-type": "text/html"}
        elsewhere = "https://another.example.org/product/different"
        self.replies[a] = (200, headers, html(dict(product(), url=elsewhere)), a)
        self.replies[b] = (200, headers, html(product("B", url="/products/different")), b)
        self.replies[c] = (200, headers, html(dict(product("C"), name="<img src=x>", url="/products/c")), c)
        page = self.read(a, b, c)
        self.assertContains(page, "商品链接不一致", count=2)
        self.assertNotContains(page, elsewhere)
        self.assertNotContains(page, "<img src=x>")
        self.assertEqual([r.item for r in page.context["price_preview"]], ["C"])
        self.assertEqual([x.args[0] for x in self.fetch.call_args_list], [a, b, c])


class ProtectedPriceReaderTests(SimpleTestCase):
    def test_existing_reader_refuses_mixed_dns_and_keeps_the_original_pinned_target(self):
        from enterprise_portal.tests_owner_sitemap_monitor import PRIVATE_DNS, PUBLIC_DNS

        meta = dict(urls=[SHOP + "a"], market="X", store="Fixture", observed=timezone.localdate(),
                    unit="roll", count=Decimal("1"))
        with (patch.object(reader.socket, "getaddrinfo", return_value=[PUBLIC_DNS, PRIVATE_DNS]) as dns,
              patch.object(reader.socket, "socket") as sock,
              patch.object(reader.http.client, "HTTPSConnection") as https):
            self.assertFalse(retail_pages.public_prices(meta)[0])
            https.assert_not_called()
            dns.return_value = [PUBLIC_DNS]
            transport = https.return_value
            response = transport.getresponse.return_value
            response.status = 200
            response.getheaders.return_value = [("Content-Type", "text/html")]
            response.read1.side_effect = [html(product()), b""]
            rows, errors = retail_pages.public_prices(meta)
            self.assertEqual(len(rows), 1)
            self.assertFalse(errors)
            self.assertEqual(https.call_args.args, ("shop.example.org", 443))
            self.assertEqual(transport.request.call_args.args, ("GET", "/products/a"))
            headers = transport.request.call_args.kwargs["headers"]
            self.assertFalse({"cookie", "authorization", "proxy-authorization"} & {k.lower() for k in headers})
            transport._create_connection(None, 1)
            sock.return_value.connect.assert_called_once_with(PUBLIC_DNS[-1])

    def test_expired_batch_never_calls_transport(self):
        with (patch.object(reader, "_resolve_public", return_value=sentinel.pin),
              patch.object(reader, "_pinned_https_get") as fetch,
              patch.object(reader.time, "monotonic", side_effect=[0, 60])):
            rows, errors = retail_pages.public_prices({"urls": [SHOP + "a", SHOP + "b"]})
            self.assertFalse(rows)
            self.assertIn("超时", errors[0])
            fetch.assert_not_called()
