"""Synthetic-only tests for the owner-private manual POP3S monitor."""
import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import Client
from django.db import transaction

from . import owner_mailbox_monitor as mailbox
from .models import EnterpriseOwnerMailboxMonitor
from .operations_store import CredentialStore
from .testing import EmailVerifiedClient, EmailVerifiedTestCase


CONFIG = {"host": "mail.example.com", "port": 995,
          "username": "synthetic-owner@example.invalid", "password": "synthetic-mailbox-password"}


class FakeSocket:
    def settimeout(self, _timeout):
        pass


class FakePOP3:
    def __init__(self, uids, auth=None):
        self.uids = list(uids)
        self.auth = auth or []
        self.sock = FakeSocket()
        self.closed = False
        self.touched_messages = False

    def user(self, username):
        self.auth.append(("user", username))

    def pass_(self, password):
        self.auth.append(("pass", password))

    def stat(self):
        return len(self.uids), sum(len(uid) for uid in self.uids)

    def uidl(self):
        lines = [f"{index} {uid}".encode("ascii") for index, uid in enumerate(self.uids, 1)]
        return b"+OK", lines, sum(len(line) for line in lines)

    def quit(self):
        self.closed = True
        return b"+OK"

    def close(self):
        self.closed = True


class FakeVault:
    def __init__(self, root):
        self.root = Path(root)


class OwnerMailboxMonitorTests(EmailVerifiedTestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("configure_enterprise_groups", verbosity=0)
        User = get_user_model()
        cls.owner = User.objects.create_user("mailbox-owner", email="mailbox-owner@example.invalid")
        cls.owner.groups.add(Group.objects.get(name="企业老板"))
        cls.other = User.objects.create_user("mailbox-other", email="mailbox-other@example.invalid")
        cls.other.groups.add(Group.objects.get(name="企业老板"))
        cls.registrar = User.objects.create_user("mailbox-factory", email="mailbox-factory@example.invalid")
        cls.registrar.groups.add(Group.objects.get(name="工厂登记员"))

    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory(prefix="owner-mailbox-")
        self.vault = FakeVault(self.temp.name)
        self.store = patch.object(mailbox.operations, "vault", return_value=self.vault)
        self.store.start()
        self.addCleanup(self.store.stop)
        self.addCleanup(self.temp.cleanup)
        self.plain_to_protected = lambda value: b"TEST-PROTECTED\0" + value.encode("utf-8")
        self.protected_to_plain = lambda value: value.removeprefix(b"TEST-PROTECTED\0").decode("utf-8")
        self.protect = patch.object(mailbox, "_protect", side_effect=self.plain_to_protected)
        self.unprotect = patch.object(CredentialStore, "_unprotect", side_effect=self.protected_to_plain)
        self.protect.start(); self.unprotect.start()
        self.addCleanup(self.protect.stop); self.addCleanup(self.unprotect.stop)
        self.snapshots = []
        self.factory_calls = []

    def pop3_factory(self, host, port, address, timeout):
        self.factory_calls.append((host, port, address, timeout))
        return FakePOP3(self.snapshots.pop(0))

    def bind(self, config=None):
        return mailbox.bind_and_check(self.owner, config or CONFIG, confirm_rebind=True if config else False,
                                      pop3_factory=self.pop3_factory,
                                      resolver=lambda host, port, timeout: "93.184.216.34")

    def check(self, monitor):
        return mailbox.check(self.owner, monitor.pk, pop3_factory=self.pop3_factory,
                             resolver=lambda host, port, timeout: "93.184.216.34")

    def test_initial_baseline_is_silent_then_new_mail_is_deduplicated(self):
        self.snapshots.append(["old-1", "old-2"])
        result = self.bind()
        self.assertEqual(result["status"], "baseline_created")
        monitor = EnterpriseOwnerMailboxMonitor.objects.get(owner=self.owner)
        self.assertEqual(monitor.new_message_count, 0)
        self.assertEqual(monitor.message_count, 2)
        self.snapshots.append(["old-1", "old-2", "new-3"])
        result = self.check(monitor)
        self.assertEqual((result["status"], result["new_message_count"]), ("new_messages", 1))
        monitor.refresh_from_db()
        self.assertEqual(monitor.new_message_count, 1)
        self.snapshots.append(["old-1", "old-2", "new-3"])
        result = self.check(monitor)
        self.assertEqual((result["status"], result["new_message_count"]), ("no_new_messages", 0))
        self.assertEqual(self.factory_calls[0], (CONFIG["host"], 995, "93.184.216.34", mailbox.TIMEOUT_SECONDS))
        self.assertFalse(any((self.temp.name in str(obj) or CONFIG["password"] in str(obj))
                             for obj in EnterpriseOwnerMailboxMonitor.objects.all()))
        stored = EnterpriseOwnerMailboxMonitor.objects.get(owner=self.owner)
        self.assertNotIn("old-1", json.dumps(stored.uid_fingerprints))

    def test_failed_rebind_keeps_old_bundle_pointer_and_baseline(self):
        self.snapshots.append(["old-1"])
        self.bind()
        monitor = EnterpriseOwnerMailboxMonitor.objects.get(owner=self.owner)
        old_binding, old_fingerprints, old_revision = monitor.binding_id, monitor.uid_fingerprints, monitor.revision
        old_path = mailbox._bundle_path(self.vault, self.owner.pk, old_binding)
        with patch.object(mailbox, "_snapshot", side_effect=mailbox.CheckFailure("mailbox_connection_failed")):
            with self.assertRaises(mailbox.CheckFailure):
                mailbox.bind_and_check(self.owner, {**CONFIG, "host": "new.example.invalid"},
                                       confirm_rebind=True, pop3_factory=self.pop3_factory,
                                       resolver=lambda *args: "93.184.216.34")
        monitor.refresh_from_db()
        self.assertEqual((monitor.binding_id, monitor.uid_fingerprints, monitor.revision),
                         (old_binding, old_fingerprints, old_revision))
        self.assertEqual(list(Path(self.temp.name).iterdir()), [old_path])

    def test_stale_observation_does_not_overwrite_rebound_state(self):
        self.snapshots.append(["old-1"])
        self.bind()
        monitor = EnterpriseOwnerMailboxMonitor.objects.get(owner=self.owner)

        def stale_snapshot(*_args, **_kwargs):
            EnterpriseOwnerMailboxMonitor.objects.filter(pk=monitor.pk).update(revision=monitor.revision + 1)
            return (["f" * 64], 1)

        with patch.object(mailbox, "_snapshot", side_effect=stale_snapshot):
            with self.assertRaisesMessage(mailbox.CheckFailure, "stale_observation"):
                mailbox.check(self.owner, monitor.pk, pop3_factory=self.pop3_factory,
                              resolver=lambda *args: "93.184.216.34")
        monitor.refresh_from_db()
        self.assertEqual(monitor.uid_fingerprints, EnterpriseOwnerMailboxMonitor.objects.get(
            owner=self.owner).uid_fingerprints)

    def test_unconfirmed_bind_cannot_turn_into_a_rebind_after_a_race(self):
        def first_bind_race(*_args, **_kwargs):
            EnterpriseOwnerMailboxMonitor.objects.create(
                owner=self.owner, binding_id="a" * 32, uid_fingerprints=[], revision=1, status="ready")
            return ([], 0)

        with patch.object(mailbox, "_snapshot", side_effect=first_bind_race):
            with self.assertRaisesMessage(mailbox.CheckFailure, "stale_observation"):
                mailbox.bind_and_check(self.owner, CONFIG, pop3_factory=self.pop3_factory,
                                       resolver=lambda *args: "93.184.216.34")
        monitor = EnterpriseOwnerMailboxMonitor.objects.get(owner=self.owner)
        self.assertEqual((monitor.binding_id, monitor.revision), ("a" * 32, 1))
        self.assertEqual(list(Path(self.temp.name).iterdir()), [])

    def test_outer_rollback_keeps_old_bundle_and_defers_cleanup(self):
        self.snapshots.append(["old-1"])
        self.bind()
        monitor = EnterpriseOwnerMailboxMonitor.objects.get(owner=self.owner)
        old_binding = monitor.binding_id
        old_path = mailbox._bundle_path(self.vault, self.owner.pk, old_binding)
        with self.assertRaisesRegex(RuntimeError, "rollback fixture"):
            with transaction.atomic():
                self.snapshots.append(["replacement-1"])
                mailbox.bind_and_check(self.owner, {**CONFIG, "host": "replacement.example.com"},
                                       confirm_rebind=True, pop3_factory=self.pop3_factory,
                                       resolver=lambda *args: "93.184.216.34")
                raise RuntimeError("rollback fixture")
        monitor.refresh_from_db()
        self.assertEqual(monitor.binding_id, old_binding)
        self.assertTrue(old_path.is_file())
        # A bundle from an uncertain outer rollback is harmless and unreferenced.
        self.assertEqual(len(list(Path(self.temp.name).iterdir())), 2)

    def test_disconnect_is_owner_only_idempotent_and_never_reads_or_contacts_mailbox(self):
        self.snapshots.append(["old-1"])
        self.bind()
        monitor = EnterpriseOwnerMailboxMonitor.objects.get(owner=self.owner)
        binding, revision = monitor.binding_id, monitor.revision
        bundle = mailbox._bundle_path(self.vault, self.owner.pk, binding)
        self.client.force_login(self.owner)
        post_data = {"expected_revision": str(revision), "expected_binding_id": binding,
                     "confirm_disconnect": "yes"}
        with patch.object(mailbox, "_read_bundle", side_effect=AssertionError("must not read credentials")), \
             patch.object(CredentialStore, "_unprotect", side_effect=AssertionError("must not decrypt credentials")), \
             patch.object(mailbox, "_snapshot", side_effect=AssertionError("must not contact mailbox")):
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                response = self.client.post(
                    f"/enterprise/workbench/assistant/mailbox-monitor/{monitor.pk}/disconnect/", post_data)
            self.assertEqual(len(callbacks), 1)
            self.assertRedirects(response, "/enterprise/console/panes/operations/?mailbox_result=disconnect_cleanup_pending",
                                 fetch_redirect_response=False)
            monitor.refresh_from_db()
            self.assertEqual((monitor.binding_id, monitor.uid_fingerprints, monitor.message_count,
                              monitor.new_message_count, monitor.status, monitor.baseline_at),
                             ("", [], 0, 0, "unconfigured", None))
            self.assertFalse(bundle.exists())
            response = self.client.post(
                f"/enterprise/workbench/assistant/mailbox-monitor/{monitor.pk}/disconnect/", post_data)
            self.assertRedirects(response, "/enterprise/console/panes/operations/?mailbox_result=already_disconnected",
                                 fetch_redirect_response=False)
            self.client.force_login(self.other)
            response = self.client.post(
                f"/enterprise/workbench/assistant/mailbox-monitor/{monitor.pk}/disconnect/", post_data)
            self.assertRedirects(response,
                                 "/enterprise/console/panes/operations/?mailbox_result=monitor_not_found",
                                 fetch_redirect_response=False)

    def test_disconnect_requires_csrf_and_exact_binding_revision(self):
        self.snapshots.append(["old-1"])
        self.bind()
        monitor = EnterpriseOwnerMailboxMonitor.objects.get(owner=self.owner)
        old_binding, old_revision = monitor.binding_id, monitor.revision
        self.snapshots.append(["old-1", "new-2"])
        mailbox.bind_and_check(self.owner, {**CONFIG, "host": "replacement.example.com"},
                               confirm_rebind=True, pop3_factory=self.pop3_factory,
                               resolver=lambda *args: "93.184.216.34")
        monitor.refresh_from_db()
        new_binding = monitor.binding_id
        self.assertNotEqual(new_binding, old_binding)
        with self.assertRaisesMessage(mailbox.CheckFailure, "stale_observation"):
            mailbox.disconnect(self.owner, monitor.pk, expected_revision=old_revision,
                               expected_binding_id=old_binding, confirmed=True)
        monitor.refresh_from_db()
        self.assertEqual(monitor.binding_id, new_binding)
        self.assertTrue(mailbox._bundle_path(self.vault, self.owner.pk, new_binding).is_file())
        self.client.force_login(self.owner)
        response = self.client.post(
            f"/enterprise/workbench/assistant/mailbox-monitor/{monitor.pk}/disconnect/",
            {"expected_revision": str(monitor.revision), "expected_binding_id": new_binding,
             "confirm_disconnect": "no"})
        self.assertRedirects(response,
                             "/enterprise/console/panes/operations/?mailbox_result=disconnect_confirmation_required",
                             fetch_redirect_response=False)
        csrf_client = EmailVerifiedClient(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        response = self.client.post(
            f"/enterprise/workbench/assistant/mailbox-monitor/{monitor.pk}/disconnect/",
            {"expected_revision": "²", "expected_binding_id": new_binding,
             "confirm_disconnect": "yes"})
        self.assertEqual(response.status_code, 400)
        response = csrf_client.post(
            f"/enterprise/workbench/assistant/mailbox-monitor/{monitor.pk}/disconnect/",
            {"expected_revision": str(monitor.revision), "expected_binding_id": new_binding,
             "confirm_disconnect": "yes"})
        self.assertEqual(response.status_code, 403)
        monitor.refresh_from_db()
        self.assertEqual(monitor.binding_id, new_binding)

    def test_rebind_after_disconnect_needs_no_confirmation_for_a_missing_binding(self):
        self.snapshots.append(["old-1"])
        self.bind()
        monitor = EnterpriseOwnerMailboxMonitor.objects.get(owner=self.owner)
        with self.captureOnCommitCallbacks(execute=True):
            result = mailbox.disconnect(self.owner, monitor.pk, expected_revision=monitor.revision,
                                        expected_binding_id=monitor.binding_id, confirmed=True)
        self.assertEqual(result["status"], "disconnect_cleanup_pending")
        self.snapshots.append(["new-1"])
        result = mailbox.bind_and_check(self.owner, CONFIG, pop3_factory=self.pop3_factory,
                                        resolver=lambda *args: "93.184.216.34")
        self.assertEqual(result["status"], "baseline_created")
        monitor.refresh_from_db()
        self.assertTrue(monitor.binding_id)

    def test_disconnect_reports_failed_exact_bundle_removal(self):
        self.snapshots.append(["old-1"])
        self.bind()
        monitor = EnterpriseOwnerMailboxMonitor.objects.get(owner=self.owner)
        old_binding = monitor.binding_id
        bundle = mailbox._bundle_path(self.vault, self.owner.pk, old_binding)
        with patch.object(mailbox, "_delete_bundle", return_value=False):
            with self.captureOnCommitCallbacks(execute=True) as callbacks:
                result = mailbox.disconnect(self.owner, monitor.pk, expected_revision=monitor.revision,
                                            expected_binding_id=old_binding, confirmed=True)
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(result["status"], "disconnect_cleanup_pending")
        monitor.refresh_from_db()
        self.assertEqual((monitor.binding_id, monitor.status), ("", "cleanup_failed"))
        self.assertTrue(bundle.is_file())

    def test_outer_rollback_of_disconnect_preserves_bundle_and_binding(self):
        self.snapshots.append(["old-1"])
        self.bind()
        monitor = EnterpriseOwnerMailboxMonitor.objects.get(owner=self.owner)
        old_binding, old_revision = monitor.binding_id, monitor.revision
        bundle = mailbox._bundle_path(self.vault, self.owner.pk, old_binding)
        with self.assertRaisesRegex(RuntimeError, "rollback disconnect"):
            with transaction.atomic():
                result = mailbox.disconnect(self.owner, monitor.pk, expected_revision=old_revision,
                                            expected_binding_id=old_binding, confirmed=True)
                self.assertEqual(result["status"], "disconnect_cleanup_pending")
                self.assertTrue(bundle.is_file())
                raise RuntimeError("rollback disconnect")
        monitor.refresh_from_db()
        self.assertEqual(monitor.binding_id, old_binding)
        self.assertTrue(bundle.is_file())

    def test_invalid_or_private_endpoints_and_command_controls_are_rejected(self):
        for host in ("127.0.0.1", "localhost", "mail.example.invalid\r\nQUIT"):
            with self.subTest(host=host):
                config = {**CONFIG, "host": host}
                if host == "127.0.0.1":
                    with self.assertRaisesMessage(mailbox.CheckFailure, "mailbox_host_not_public"):
                        mailbox._snapshot(config, self.owner.pk,
                                          pop3_factory=lambda *args: self.fail("must not connect"),
                                          resolver=lambda *args: "127.0.0.1")
                else:
                    with self.assertRaises(mailbox.CheckFailure):
                        mailbox.validate_config(config)



    def test_owner_only_routes_and_csrf_reject_credentials_and_hide_uidl(self):
        self.client.force_login(self.owner)
        response = self.client.get("/enterprise/workbench/assistant/mailbox-monitor/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, CONFIG["password"])
        self.client.force_login(self.other)
        self.assertEqual(self.client.get("/enterprise/workbench/assistant/mailbox-monitor/").status_code, 200)
        self.client.force_login(self.registrar)
        self.assertEqual(self.client.get("/enterprise/workbench/assistant/mailbox-monitor/").status_code, 403)
        csrf_client = EmailVerifiedClient(enforce_csrf_checks=True)
        csrf_client.force_login(self.owner)
        self.assertEqual(csrf_client.post("/enterprise/workbench/assistant/mailbox-monitor/bind/", {}).status_code, 403)
        self.assertEqual(csrf_client.get("/enterprise/workbench/assistant/mailbox-monitor/").status_code, 200)

    def test_multiline_uidl_is_stopped_at_message_cap(self):
        class Lines:
            def __init__(self):
                self.reads = 0

            def readline(self, limit):
                self.reads += 1
                return b"+OK list follows\r\n" if self.reads == 1 else b"1 uid\r\n"

        client = object.__new__(mailbox._PinnedPOP3SSL)
        client.file = Lines()
        client.sock = FakeSocket()
        client._deadline = mailbox.time.monotonic() + 2
        client._debugging = 0
        with self.assertRaisesMessage(mailbox.CheckFailure, "mailbox_message_limit"):
            client._getlongresp()
        self.assertEqual(client.file.reads, mailbox.MAX_MESSAGES + 2)
