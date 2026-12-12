from types import SimpleNamespace
from unittest.mock import patch

from django.template.loader import render_to_string
from django.test import RequestFactory, SimpleTestCase, override_settings
from django.urls import resolve, reverse
from django.urls.exceptions import Resolver404

from enterprise_portal import prospecting
from workbench.prospecting.views import SearchForm


@override_settings(ROOT_URLCONF="config.enterprise_urls")
class EnterpriseProspectingTests(SimpleTestCase):
    def setUp(self):
        self.factory = RequestFactory()
        self.anonymous = SimpleNamespace(is_authenticated=False, verified=False, customer_insights=False)
        self.registrar = SimpleNamespace(is_authenticated=True, verified=True, customer_insights=False)
        self.owner = SimpleNamespace(is_authenticated=True, verified=True, customer_insights=True, pk=37)
        self.path = reverse("enterprise-prospect-discovery")

    def request(self, method, user, **kwargs):
        request = getattr(self.factory, method)(self.path, **kwargs)
        request.user = user
        return request

    def auth_patches(self):
        return (
            patch("enterprise_portal.prospecting.is_verified_enterprise_session",
                  side_effect=lambda request: request.user.verified),
            patch("enterprise_portal.prospecting.capability_policy",
                  side_effect=lambda user: {"customer_insights": user.customer_insights}),
        )

    def test_anonymous_and_registrar_post_cannot_start_a_search(self):
        data = {"mode": "retailer", "product": "synthetic ribbon", "market": "US"}
        with self.auth_patches()[0], self.auth_patches()[1], \
             patch("enterprise_portal.prospecting.service.start") as start:
            anonymous = prospecting.discovery(self.request("post", self.anonymous, data=data))
            registrar = prospecting.discovery(self.request("post", self.registrar, data=data))
            owner_without_scope = prospecting.discovery(self.request(
                "post", SimpleNamespace(is_authenticated=True, verified=True, customer_insights=False, pk=38), data=data,
            ))
        self.assertEqual(anonymous.status_code, 401)
        self.assertEqual(registrar.status_code, 403)
        self.assertEqual(owner_without_scope.status_code, 403)
        start.assert_not_called()

    def test_owner_search_creation_and_advance_are_bound_to_the_verified_user(self):
        data = {"mode": "retailer", "product": "synthetic ribbon", "market": "US"}
        selected = SimpleNamespace(pk=17, criteria="a" * 64)
        with self.auth_patches()[0], self.auth_patches()[1], \
             patch("enterprise_portal.prospecting.service.start", return_value=selected) as start, \
             patch("enterprise_portal.prospecting.service.advance") as advance:
            response = prospecting.discovery(self.request("post", self.owner, data=data))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], self.path + "?search=" + "a" * 64)
        start.assert_called_once()
        self.assertIs(start.call_args.kwargs["owner"], self.owner)
        advance.assert_called_once_with(17, owner=self.owner)

    def test_search_key_lookup_and_retries_are_owner_scoped(self):
        key = "b" * 64
        selected = SimpleNamespace(
            pk=29, criteria=key, mode="retailer", product="synthetic ribbon", market="US", site={},
        )
        owner_query = SimpleNamespace(first=lambda: selected)
        with self.auth_patches()[0], self.auth_patches()[1], \
             patch("enterprise_portal.prospecting.ProspectSearch.objects.filter", return_value=owner_query) as search, \
             patch("enterprise_portal.prospecting.service.retry") as retry, \
             patch("enterprise_portal.prospecting.service.advance") as advance:
            response = prospecting.discovery(self.request("post", self.owner, data={"action": "retry"},
                                                           QUERY_STRING="search=" + key))
        self.assertEqual(response.status_code, 302)
        search.assert_called_once_with(criteria=key, owner_key=str(self.owner.pk))
        retry.assert_called_once_with(29, owner=self.owner)
        advance.assert_called_once_with(29, owner=self.owner)

    def test_foreign_search_is_not_found_and_query_controls_are_bounded(self):
        key = "c" * 64
        owner_query = SimpleNamespace(first=lambda: None)
        with self.auth_patches()[0], self.auth_patches()[1], \
             patch("enterprise_portal.prospecting.ProspectSearch.objects.filter", return_value=owner_query) as search:
            foreign = prospecting.discovery(self.request("get", self.owner, QUERY_STRING="search=" + key))
            bad_page = prospecting.discovery(self.request("get", self.owner, QUERY_STRING="history_page=0"))
        self.assertEqual(foreign.status_code, 404)
        search.assert_called_once_with(criteria=key, owner_key=str(self.owner.pk))
        self.assertEqual(bad_page.status_code, 400)

    def test_unscoped_legacy_prospect_route_is_absent_from_enterprise_urlconf(self):
        with self.assertRaises(Resolver404):
            resolve("/customers/discover", urlconf="config.enterprise_urls")

    def test_customer_insights_directory_links_to_owner_prospecting_only_with_capability(self):
        link = reverse("enterprise-prospect-discovery")
        context = {
            "customer_title": "客户洞察",
            "caps": {"business_data": True, "customer_data": True, "customer_insights": True},
            "page": SimpleNamespace(paginator=SimpleNamespace(count=0), has_other_pages=False),
            "customers": [], "query": "", "page_query": "",
        }
        rendered = render_to_string("workbench/enterprise_customer_directory.html", context)
        self.assertIn(f'<a class="button secondary" href="{link}">寻找新客户</a>', rendered)
        context["caps"]["customer_insights"] = False
        context["customer_title"] = "客户名录"
        rendered = render_to_string("workbench/enterprise_customer_directory.html", context)
        self.assertNotIn(f'href="{link}"', rendered)

    def test_prospecting_route_and_return_navigation_use_the_same_personal_host(self):
        prospect = reverse("enterprise-prospect-discovery")
        customers = reverse("enterprise-workbench-customers")
        self.assertEqual(resolve(prospect).url_name, "enterprise-prospect-discovery")
        rendered = render_to_string("workbench/prospect_discovery.html", {
            "business_embed": True, "enterprise_business_pane": True,
            "form": SearchForm(), "history": [],
        })
        self.assertIn(f'href="{customers}"', rendered)
        self.assertNotIn('href="/customers"', rendered)

    def test_unscoped_legacy_prospect_route_is_absent_from_enterprise_urlconf(self):
        with self.assertRaises(Resolver404):
            resolve("/customers/discover", urlconf="config.enterprise_urls")
