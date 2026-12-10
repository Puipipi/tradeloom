from unittest.mock import patch

from django.test import SimpleTestCase, override_settings
from django.urls import reverse


@override_settings(ROOT_URLCONF="config.urls")
class LegacyProspectingAccessTests(SimpleTestCase):
    def test_default_workbench_endpoint_is_loopback_only(self):
        endpoint = reverse("prospect-discovery")
        with patch("workbench.prospecting.views.service.start") as start:
            response = self.client.post(
                endpoint, {"mode": "retailer", "product": "synthetic", "market": "US"},
                REMOTE_ADDR="192.0.2.44",
            )
        self.assertEqual(response.status_code, 403)
        start.assert_not_called()

    def test_default_workbench_endpoint_rejects_cross_site_posts_before_service_calls(self):
        endpoint = reverse("prospect-discovery")
        with patch("workbench.prospecting.views.service.start") as start:
            response = self.client.post(
                endpoint, {"mode": "retailer", "product": "synthetic", "market": "US"},
                HTTP_SEC_FETCH_SITE="cross-site",
            )
        self.assertEqual(response.status_code, 403)
        start.assert_not_called()
