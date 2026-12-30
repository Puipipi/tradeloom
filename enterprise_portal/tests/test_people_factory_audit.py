"""Ordinary accounts can have factory scope without the fixed registrar role."""
from secrets import token_urlsafe
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.db import IntegrityError, transaction
from django.db.models.signals import m2m_changed
from django.test import TransactionTestCase
from django.urls import reverse

from enterprise_portal.models import EnterpriseEntry
from enterprise_portal.testing import EmailVerifiedClient


CHANNEL = "tradeloom.operations.audit"


class PeopleFactoryAuditTests(TransactionTestCase):
    client_class = EmailVerifiedClient

    def setUp(self):
        super().setUp()
        users = get_user_model().objects
        self.admin = users.create_superuser("private-operator")
        self.worker = users.create_user("private-member", email="private@example.invalid")
        self.role = Group.objects.create(name="private-registration-role")
        self.role.permissions.add(*Permission.objects.filter(
            content_type__app_label="enterprise_portal", codename__in=["view_enterpriseentry", "add_enterpriseentry"]))
        self.a = Group.objects.create(name="工厂:Private-Z")
        self.b = Group.objects.create(name="工厂:Private-A")
        self.worker.groups.add(self.role, self.a)
        self.url = reverse("enterprise-account-edit", args=[self.worker.pk])
        self.client.force_login(self.admin)

    def assign(self, *scopes):
        return self.client.post(self.url, {
            "username": self.worker.username, "groups": [self.role.pk, *(g.pk for g in scopes)]})

    def event(self, before, after, new=None):
        def ids(groups):
            return "[" + ",".join(map(str, sorted(g.pk for g in groups))) + "]"

        return (f"people_edit actor_id={self.admin.pk} target_type=user target_id={(new or self.worker).pk} "
                f"action={'add' if new else 'change'} factory_ids_before={ids(before)} factory_ids_after={ids(after)}")

    def test_opposite_transfers_match_the_workers_visible_records(self):
        rows = [EnterpriseEntry.objects.create(created_by=self.admin, factory_group=g, body="private-text")
                for g in (self.a, self.b, None)]
        viewer = self.client_class()
        viewer.force_login(self.worker)

        def visible():
            response = viewer.get(reverse("enterprise-records-api"))
            self.assertEqual(response.status_code, 200)
            return [row["id"] for row in response.json()["results"]]

        self.assertEqual(visible(), [rows[0].pk])
        with self.assertLogs(CHANNEL, "INFO") as logged:
            self.assertEqual(self.assign(self.b).status_code, 302)
            self.assertEqual(visible(), [rows[1].pk])
            self.assertEqual(self.assign(self.a).status_code, 302)
            self.assertEqual(visible(), [rows[0].pk])
        self.assertEqual([r.getMessage() for r in logged.records], [
            self.event([self.a], [self.b]), self.event([self.b], [self.a])])

    def test_multiple_factories_noop_and_clear_are_snapshotted_before_commit(self):
        both = [self.a, self.b]
        with self.assertLogs(CHANNEL, "INFO") as logged:
            with transaction.atomic():
                self.assertEqual(self.assign(self.b, self.a, self.b).status_code, 302)
                self.assertEqual(self.assign(*both).status_code, 302)
                self.assertEqual(self.assign().status_code, 302)
                self.assertEqual(logged.records, [])
        self.assertEqual([r.getMessage() for r in logged.records], [
            self.event([self.a], both), self.event(both, both), self.event(both, [])])
        self.assertEqual(list(self.worker.groups.all()), [self.role])

    def test_explicit_empty_selection_removes_last_scope_and_plain_role_is_not_logged(self):
        with self.assertLogs(CHANNEL, "INFO") as logged:
            cleared = self.client.post(self.url, {"username": self.worker.username, "present_groups": "1"})
            self.assertEqual(cleared.status_code, 302)
            self.assertFalse(self.worker.groups.exists())
            self.assertEqual(self.assign().status_code, 302)
            self.assertEqual(self.assign(self.b).status_code, 302)
        self.assertEqual([r.getMessage() for r in logged.records], [
            self.event([self.a], []),
            f"people_edit actor_id={self.admin.pk} target_type=user target_id={self.worker.pk} action=change",
            self.event([], [self.b])])

    def test_after_snapshot_is_the_database_result(self):
        changed = Group.objects.create(name="工厂:Private-C")
        through = self.worker.groups.through

        def adjust(sender, action, instance, **kwargs):
            if instance.pk == self.worker.pk and action == "post_add":
                sender.objects.filter(user_id=instance.pk, group_id=self.b.pk).update(group_id=changed.pk)

        m2m_changed.connect(adjust, sender=through)
        try:
            with self.assertLogs(CHANNEL, "INFO") as logged:
                self.assertEqual(self.assign(self.b).status_code, 302)
        finally:
            m2m_changed.disconnect(adjust, sender=through)
        self.assertTrue(self.worker.groups.filter(pk=changed.pk).exists())
        self.assertEqual([r.getMessage() for r in logged.records], [self.event([self.a], [changed])])

    def test_no_assignment_event_on_rollback_failed_write_or_denial(self):
        with self.assertNoLogs(CHANNEL, "INFO"):
            with transaction.atomic():
                self.assertEqual(self.assign(self.b).status_code, 302)
                transaction.set_rollback(True)
            with patch.object(type(self.worker.groups), "set", side_effect=IntegrityError("fixture")):
                self.assertEqual(self.assign(self.b).status_code, 200)
            self.client.force_login(self.worker)
            self.assertEqual(self.assign(self.b).status_code, 403)
        self.assertCountEqual(self.worker.groups.all(), [self.role, self.a])

    def test_new_account_records_only_factory_ids_and_never_credentials(self):
        password = token_urlsafe(24)
        with self.assertLogs(CHANNEL, "INFO") as logged:
            response = self.client.post(reverse("enterprise-account-add"), {
                "username": "private-new", "groups": [self.b.pk, self.role.pk],
                "password1": password, "password2": password})
            self.assertEqual(response.status_code, 302)
        new = get_user_model().objects.get(username="private-new")
        self.assertEqual([r.getMessage() for r in logged.records], [self.event([], [self.b], new)])

    def test_partial_edit_does_not_publish_scopes_or_clear_memberships(self):
        with self.assertLogs(CHANNEL, "INFO") as logged:
            response = self.client.post(self.url, {"username": self.worker.username, "last_name": "private"})
            self.assertEqual(response.status_code, 302)
        self.assertCountEqual(self.worker.groups.all(), [self.role, self.a])
        self.assertEqual([r.getMessage() for r in logged.records], [
            f"people_edit actor_id={self.admin.pk} target_type=user target_id={self.worker.pk} action=change"])
