"""Factory-access audit checks at the actual registrar setup transaction boundary."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.db.models.signals import m2m_changed
from django.test import TransactionTestCase
from django.urls import reverse

from enterprise_portal.registrar_setup import REGISTRAR
from enterprise_portal.testing import EmailVerifiedClient
from enterprise_portal import tests_registrar_setup as setup_fixtures

CHANNEL = "tradeloom.operations.audit"


class RegistrarFactoryAuditTests(TransactionTestCase):
    client_class = EmailVerifiedClient

    def setUp(self):
        super().setUp()
        call_command("configure_enterprise_groups", verbosity=0)
        users = get_user_model().objects
        self.manager = users.create_user("private-manager", is_staff=True, is_superuser=True)
        self.target = users.create_user("private-target")
        self.first = Group.objects.create(name="工厂:Private-Z")
        self.second = Group.objects.create(name="工厂:Private-A")
        self.target.groups.add(Group.objects.get(name=REGISTRAR), self.first)
        self.url = reverse("enterprise-registrar-setup")
        self.client.force_login(self.manager)

    def change(self, *groups, active=True):
        fields = dict(action="update", user_id=self.target.pk, factory_groups=[g.pk for g in groups])
        if active:
            fields["is_active"] = "on"
        return self.client.post(self.url, fields)

    def event(self, old, new, *, before=1, after=1, target=None, action="update", actor=None):
        def ids(rows):
            return "[" + ",".join(str(row.pk) for row in rows) + "]"
        return (f"registrar_setup actor_id={(actor or self.manager).pk} target_id={(target or self.target).pk} action={action} "
                f"factory_ids_before={ids(old)} factory_ids_after={ids(new)} active_before={before} active_after={after}")

    def test_opposite_transfers_are_distinguishable_without_names_or_role_ids(self):
        with self.assertLogs(CHANNEL, "INFO") as events:
            self.assertEqual(self.change(self.second).status_code, 302)
            self.assertEqual(self.change(self.first).status_code, 302)
        self.assertEqual([r.getMessage() for r in events.records], [
            self.event([self.first], [self.second]), self.event([self.second], [self.first])])

    def test_callbacks_keep_saved_values_when_a_second_change_precedes_commit(self):
        with self.assertLogs(CHANNEL, "INFO") as events:
            with transaction.atomic():
                self.assertEqual(self.change(self.second, self.first, self.second).status_code, 302)
                self.assertEqual(self.change(self.second, self.first).status_code, 302)
                self.assertEqual(self.change(self.first, self.second, active=False).status_code, 302)
                self.assertEqual(self.change(active=False).status_code, 302)
                self.assertEqual(events.records, [])
        both = [self.first, self.second]
        self.assertEqual([r.getMessage() for r in events.records], [
            self.event([self.first], both), self.event(both, both),
            self.event(both, both, after=0), self.event(both, [], before=0, after=0)])

    def test_stale_window_starts_from_the_previous_managers_committed_groups(self):
        other = get_user_model().objects.create_user("private-other", is_staff=True, is_superuser=True)
        stale = self.client_class()
        stale.force_login(other)
        self.assertEqual(stale.get(self.url).status_code, 200)
        self.assertEqual(self.change(self.second).status_code, 302)
        with self.assertLogs(CHANNEL, "INFO") as events:
            response = stale.post(self.url, dict(action="update", user_id=self.target.pk,
                                  factory_groups=[self.first.pk], is_active="on"))
            self.assertEqual(response.status_code, 302)
        self.assertEqual([r.getMessage() for r in events.records], [
            self.event([self.second], [self.first], actor=other)])

    def test_db_state_can_differ_from_submitted_selection(self):
        third = Group.objects.create(name="工厂:Private-C")
        through = self.target.groups.through

        def replace_selection(sender, instance, action, **kwargs):
            if instance.pk == self.target.pk and action == "post_add":
                sender.objects.filter(user_id=instance.pk, group_id=self.second.pk).update(group_id=third.pk)

        m2m_changed.connect(replace_selection, sender=through)
        try:
            with self.assertLogs(CHANNEL, "INFO") as events:
                self.assertEqual(self.change(self.second).status_code, 302)
        finally:
            m2m_changed.disconnect(replace_selection, sender=through)
        self.assertTrue(self.target.groups.filter(pk=third.pk).exists())
        self.assertEqual([r.getMessage() for r in events.records], [self.event([self.first], [third])])

    def test_rollback_denial_rejected_form_and_write_failure_emit_no_assignment(self):
        with self.assertNoLogs(CHANNEL, "INFO"):
            with transaction.atomic():
                self.assertEqual(self.change(self.second, active=False).status_code, 302)
                self.assertEqual(self.client.post(self.url, dict(action="factory", factory_name="Private-R")).status_code, 302)
                transaction.set_rollback(True)
            self.assertFalse(Group.objects.filter(name="工厂:Private-R").exists())
            self.assertEqual(self.change(Group.objects.get(name=REGISTRAR)).status_code, 200)
            with patch.object(type(self.target.groups), "set", side_effect=IntegrityError("synthetic")):
                self.assertEqual(self.change(self.second, active=False).status_code, 200)
            self.client.force_login(self.target)
            self.assertEqual(self.change(self.second).status_code, 403)
        self.target.refresh_from_db()
        self.assertTrue(self.target.is_active)
        self.assertTrue(self.target.groups.filter(pk=self.first.pk).exists())
        self.assertFalse(self.target.groups.filter(pk=self.second.pk).exists())

    def test_creation_has_no_prior_access_and_rollback_cannot_claim_a_new_account(self):
        payload = setup_fixtures.RegistrarSetupTests.create_payload(self, factory_groups=[self.second.pk, self.first.pk])
        request = f"registrar_create_requested actor_id={self.manager.pk}"
        with self.assertLogs(CHANNEL, "INFO") as events:
            with transaction.atomic():
                self.assertEqual(self.client.post(self.url, payload).status_code, 302)
                transaction.set_rollback(True)
        self.assertFalse(get_user_model().objects.filter(username=payload["username"]).exists())
        self.assertEqual([r.getMessage() for r in events.records], [request])
        with self.assertLogs(CHANNEL, "INFO") as events:
            self.assertEqual(self.client.post(self.url, payload).status_code, 302)
        user = get_user_model().objects.get(username=payload["username"])
        self.assertEqual([r.getMessage() for r in events.records], [
            request, self.event([], [self.first, self.second], before="none", action="create", target=user)])

    def test_factory_creation_is_not_a_registrar_membership_change(self):
        with self.assertLogs(CHANNEL, "INFO") as events:
            with transaction.atomic():
                self.assertEqual(self.client.post(self.url, dict(action="factory", factory_name="Private-X")).status_code, 302)
                factory = Group.objects.get(name="工厂:Private-X")
                self.assertEqual(events.records, [])
        self.assertEqual([r.getMessage() for r in events.records], [
            f"registrar_setup actor_id={self.manager.pk} target_id={factory.pk} action=factory"])
