"""A real managed Waitress host runs the owner-private follow-up cycle."""
import socket
import threading
import time
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from enterprise_portal.models import OwnerCustomerFollowupOutcome, OwnerCustomerFollowupPrediction
from enterprise_portal.testing import EmailVerifiedClient
from workbench.models import Customer

from .test_workbooks import initialize_test_store


class _PrivateWorkbookFixtureMixin:
    @staticmethod
    def _fixture_class():
        from .test_customer_evidence_private import PrivateCustomerEvidenceReviewTests

        return PrivateCustomerEvidenceReviewTests

    def _workbook(self, *args, **kwargs):
        return self._fixture_class()._workbook(*args, **kwargs)

    def _post(self, *args, **kwargs):
        return self._fixture_class()._post(*args, **kwargs)

    def _owned_inquiry(self, *args, **kwargs):
        return self._fixture_class()._owned_inquiry(self, *args, **kwargs)

    def _owned_order(self, *args, **kwargs):
        return self._fixture_class()._owned_order(self, *args, **kwargs)


class OwnerCustomerFollowupManagedHostTests(_PrivateWorkbookFixtureMixin, TransactionTestCase):
    reset_sequences = True
    client_class = EmailVerifiedClient

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        call_command("configure_enterprise_groups", verbosity=0)
        owner_group = Group.objects.get(name="企业老板")
        cls.owner = get_user_model().objects.create_user("managed-followup-owner")
        cls.owner.groups.add(owner_group)
        cls.owner.user_permissions.add(*Permission.objects.filter(
            content_type__app_label="workbench",
            codename__in=("add_customerevent", "add_customeralias", "change_customeralias", "add_customer",
                          "change_customeraction"),
        ))

    def setUp(self):
        super().setUp()
        self.storage = TemporaryDirectory(prefix="tradeloom-managed-followup-host-")
        self.addCleanup(self.storage.cleanup)
        root = Path(self.storage.name).resolve()
        self.intake_root = initialize_test_store(root)
        settings_override = override_settings(
            TRADELOOM_DATA_ROOT=root,
            TRADELOOM_INTAKE_ROOT=self.intake_root,
            MEDIA_ROOT=root / "media",
            STATIC_ROOT=root / "static",
        )
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.client = EmailVerifiedClient()
        self.client.force_login(self.owner)

    def test_enterprise_management_host_serves_before_background_prediction_and_stops_cleanly(self):
        today = timezone.localdate()
        customer, _, _ = self._owned_inquiry(
            order_ref="MANAGED-BASE", buyer="Managed host synthetic buyer",
        )
        expected_refs = {f"MANAGED-ORDER-{index}" for index in range(3)}
        for days, reference in zip((100, 80, 60), sorted(expected_refs)):
            self._owned_order(customer, today - timedelta(days=days), reference)
        self.assertFalse(OwnerCustomerFollowupPrediction.objects.filter(customer=customer).exists())

        import http.client
        from enterprise_portal.management.commands import serve_enterprise

        listener_ready = threading.Event()
        captured = {}
        real_factory = serve_enterprise.create_server

        def capture_server(application, **options):
            server = real_factory(application, **options)
            captured["server"] = server
            listener_ready.set()
            return server

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        host_thread = None
        host_settings = override_settings(SETTINGS_MODULE="config.enterprise_settings")
        host_settings.enable()
        with patch.object(serve_enterprise, "create_server", side_effect=capture_server):
            self.assertEqual(settings.SETTINGS_MODULE, "config.enterprise_settings")

            def run_management_command():
                try:
                    call_command("serve_enterprise", f"127.0.0.1:{port}", verbosity=0)
                except BaseException as error:
                    captured["error"] = error
                    listener_ready.set()

            host_thread = threading.Thread(
                target=run_management_command,
                daemon=True,
            )
            host_thread.start()
            try:
                self.assertTrue(listener_ready.wait(10), "enterprise management command did not bind Waitress")
                self.assertNotIn("error", captured, repr(captured.get("error")))
                connection_http = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                connection_http.request("GET", "/accounts/login/")
                response = connection_http.getresponse()
                response.read()
                connection_http.close()
                self.assertIn(response.status, (200, 302))

                database_name = connection.settings_dict["NAME"]
                deadline = time.monotonic() + 40
                prediction = None
                while time.monotonic() < deadline:
                    prediction = OwnerCustomerFollowupPrediction.objects.filter(
                        owner=self.owner, customer=customer, predicted_on=today,
                    ).first()
                    if prediction is not None:
                        break
                    time.sleep(0.2)
                self.assertIsNotNone(prediction, "managed follow-up cycle did not write its synthetic prediction")
                self.assertEqual(prediction.result, "recommended")
                self.assertEqual({row["order_reference"] for row in prediction.input_snapshot["orders"]}, expected_refs)
                self.assertFalse(OwnerCustomerFollowupOutcome.objects.filter(prediction=prediction).exists())
                self.assertEqual(connection.settings_dict["NAME"], database_name)
            finally:
                captured.get("server") and captured["server"].close()
                host_thread.join(timeout=35)
                host_settings.disable()
        self.assertFalse(host_thread.is_alive(), "managed command or scheduler threads outlived listener close")
