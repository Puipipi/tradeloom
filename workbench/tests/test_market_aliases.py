from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase

from workbench.prospecting import keywords, local_model, pages, routes, service
from workbench.tests.test_prospect_discovery import doc


class MarketAliasTests(TestCase):
    def test_configured_aliases_keep_the_same_search_and_sources_for_each_buyer_type(self):
        for code, aliases in (
            ("US", "美国|美國|美国市场|us|usa|United States| ＵＳ "),
            ("GB", "英国|英國|uk|gb|United Kingdom"),
            ("CA", "加拿大|ca|Canada"),
        ):
            for mode in ("retailer", "intermediary"):
                expected = routes.criteria(mode, "缎带", code)
                self.assertEqual(expected[2], code)
                self.assertTrue(routes.seed(mode, code))
                for alias in aliases.split("|"):
                    with self.subTest(mode=mode, market=alias):
                        self.assertEqual(keywords.market_name(alias), keywords.market_name(code))
                        actual = routes.criteria(mode, "缎带", alias)
                        self.assertEqual(actual[2], code)
                        self.assertEqual(actual, expected)

    def test_unknown_mixed_and_suggestion_only_markets_do_not_gain_routes(self):
        for market in ("北美", "美国/英国", "美国市场调查", "US or CA", "Germany", "España", ""):
            for mode in ("retailer", "intermediary"):
                with self.subTest(mode=mode, market=market):
                    _, _, country = routes.criteria(mode, "缎带", market)
                    self.assertEqual(country, market.casefold())
                    self.assertEqual(routes.seed(mode, country), [])

    @patch.object(local_model, "assess", return_value=({}, None, "offline"))
    @patch.object(pages, "fetch", side_effect=lambda url, **kwargs: doc(url, "<p>Example</p>"))
    def test_alias_starts_the_configured_batch_and_reopens_only_for_its_owner(self, fetch, _assess):
        owner, other = SimpleNamespace(pk=31), SimpleNamespace(pk=32)
        for mode in ("retailer", "intermediary"):
            with self.subTest(mode=mode):
                fetch.reset_mock()
                search = service.start(mode, "缎带", "美国市场", owner=owner)
                receipt = service.advance(search.pk, owner=owner).receipt
                self.assertEqual(receipt["fetched"], 2)
                self.assertCountEqual(
                    [call.args[0] for call in fetch.call_args_list],
                    [job["url"] for job in routes.seed(mode, "US")],
                )
                self.assertEqual(service.start(mode, "缎带", "美国", owner=owner), search)
                self.assertNotEqual(service.start(mode, "缎带", "美国", owner=other), search)
