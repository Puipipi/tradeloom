"""LocalOwner installation binding and revocation, with real Windows CurrentUser DPAPI."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.test import TestCase

from enterprise_portal import local_console, local_owner


@skipUnless(os.name == "nt", "LocalOwner uses Windows CurrentUser DPAPI")
class LocalOwnerSessionTests(TestCase):
    scope = "/enterprise/workbench/assistant-scope/"
    host = "127.0.0.1:48437"

    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        profile = Path(folder.name).resolve()
        self.root = profile / "TradeLoomLocalOwner" / "Data"
        self.binding = self.root / "secrets" / "local-owner.dpapi"
        self.binding.parent.mkdir(parents=True)
        (self.root / "server-config.json").write_text(json.dumps({
            "https_enabled": False, "http_port": 48437, "app_root": str(settings.BASE_DIR),
        }), encoding="utf-8")
        env = patch.dict(os.environ, LOCALAPPDATA=str(profile), TRADELOOM_ENTERPRISE_DATA_ROOT=str(self.root))
        env.start()
        self.addCleanup(env.stop)

    def open_owner(self):
        with self.captureOnCommitCallbacks(execute=True):
            key = local_owner.issue()
        self.client.cookies[settings.SESSION_COOKIE_NAME] = key
        self.assertEqual(self.client.get(self.scope, HTTP_HOST=self.host).status_code, 200)
        self.assertEqual(self.client.get("/enterprise/business/products/", HTTP_HOST=self.host).status_code, 200)
        return key

    def test_changed_or_unreadable_binding_revokes_open_session(self):
        self.open_owner()
        owner = get_user_model().objects.get()
        original = self.binding.read_bytes()
        other = local_console.dpapi(json.dumps({"version": 1, "id": owner.pk + 1}).encode(), protect=True)
        for kind, value in (("unreadable", b"invalid"), ("different", other), ("missing", None)):
            with self.subTest(binding=kind):
                key = self.open_owner()
                if value is None:
                    self.binding.unlink()
                else:
                    self.binding.write_bytes(value)
                try:
                    response = self.client.get(self.scope, HTTP_HOST=self.host)
                    self.assertEqual(response.status_code, 403)
                    self.assertEqual(self.client.get("/enterprise/business/products/", HTTP_HOST=self.host).status_code, 302)
                    self.assertFalse(Session.objects.filter(session_key=key).exists())
                finally:
                    self.binding.write_bytes(original)
        self.open_owner()
        self.assertEqual(get_user_model().objects.get().pk, owner.pk)
        self.assertEqual(self.binding.read_bytes(), original)

    def test_reopen_after_first_commit_and_reject_revoked_or_ambiguous_owner(self):
        users = get_user_model().objects
        owner = users.create_superuser(username="local_owner", password=None)
        self.open_owner()
        self.assertEqual(users.get().pk, owner.pk)
        self.assertFalse(owner.has_usable_password())
        binding = self.binding.read_bytes()
        owner.is_active = False
        owner.save(update_fields=["is_active"])
        self.assertEqual(self.client.get(self.scope, HTTP_HOST=self.host).status_code, 403)
        with self.assertRaises(local_console.LocalConsoleUnavailable):
            local_owner.issue()
        self.assertEqual(self.binding.read_bytes(), binding)
        self.binding.unlink()
        users.create_superuser(username="other_owner", password=None)
        with self.assertRaises(get_user_model().MultipleObjectsReturned):
            local_owner.issue()
        self.assertFalse(self.binding.exists())
