"""Windows filesystem checks using synthetic bytes and a stubbed trial boundary."""
import json
import secrets
import sys
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


@unittest.skipUnless(sys.platform == "win32", "Windows server file locking")
class OfflineCopyTests(unittest.TestCase):
    def setUp(self):
        from scripts import server_database_backup as backup
        self.b = backup
        files = tempfile.TemporaryDirectory()
        self.addCleanup(files.cleanup)
        self.root = Path(files.name)
        self.directory = backup.backup_directory(self.root, create=True)
        self.job = "a" * 32
        self.original = self.directory / f"tradeloom-20261127T100000000000Z-{self.job}.dump"
        self.original.write_bytes(b"synthetic archive")
        self.keys = {"django_secret_key": secrets.token_hex(32)}
        self.sig = backup.archive_digest(self.original, self.original.name, self.keys)
        backup.signature_path(self.original).write_bytes(self.sig)
        self.offline = self.directory / "offline" / self.original.name
        self.offline.parent.mkdir()
        identity = MagicMock()
        identity.objects.values_list.return_value.get.return_value = "test-company"
        self.enterContext(patch.dict(sys.modules, {
            "django.db": SimpleNamespace(connections=MagicMock()),
            "enterprise_portal.models": SimpleNamespace(CompanyIdentity=identity),
        }))
        self.trial = self.enterContext(patch.object(backup, "trial_restore", return_value={}))

    def pair(self):
        self.offline.write_bytes(self.original.read_bytes())
        self.b.signature_path(self.offline).write_bytes(self.sig)

    def verify(self, copy="offline", job=None, recheck=lambda: True):
        return self.b.verify_latest(self.directory, {}, self.keys, recheck, job or self.job, copy)

    def test_pinned_job_pair_and_bytes_must_match_before_trial(self):
        self.assertEqual(self.verify(job="b" * 32)["code"], "changed")
        self.assertEqual(self.verify()["code"], "missing-copy")
        self.pair()
        self.b.signature_path(self.offline).write_bytes(bytes(32))
        self.assertEqual(self.verify()["code"], "bad-copy")
        self.pair()
        self.offline.write_bytes(b"x" * self.original.stat().st_size)
        self.assertEqual(self.verify()["code"], "bad-copy")
        self.trial.assert_not_called()

    def test_separate_local_and_offline_success_and_later_copy_only(self):
        self.pair()
        with patch.object(self.b.time, "time", return_value=100):
            local = self.verify("local")
        self.assertTrue(local["verified"])
        self.assertFalse(local["latest"]["creationRecorded"])
        self.assertIsNone(local["latest"]["offlineAt"])
        with patch.object(self.b.time, "time", return_value=200):
            returned = self.verify()
        self.assertTrue(returned["verified"])
        self.assertEqual(returned["checkedCopy"], "offline")
        self.trial.side_effect = self.b.TrialRestoreFailure("restore-archive", "OSError")
        with patch.object(self.b.time, "time", return_value=300):
            failed = self.verify()
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["code"], "copy-only")
        self.assertNotIn("verified", failed)
        record = self.b.load_evidence(self.original, self.sig, self.keys)
        self.assertEqual((record["localAt"], record["offlineAt"], record["offlineCheckedAt"]), (100, 200, 300))
        self.assertEqual(self.offline.read_bytes(), self.original.read_bytes())
        self.assertFalse(self.offline.with_suffix(".evidence").exists())

    def test_revocation_or_copy_replacement_cannot_publish(self):
        self.pair()
        decisions = iter([True, False])
        self.assertEqual(self.verify(recheck=decisions.__next__)["code"], "denied")
        self.trial.assert_called_once()
        self.trial.side_effect = lambda *args: self.offline.write_bytes(b"changed")
        self.assertEqual(self.verify()["code"], "changed")
        self.assertFalse(self.original.with_suffix(".evidence").exists())
        self.assertFalse(list(self.directory.glob(".restore-*")))

    def test_sample_is_internal_and_invalid_evidence_fails_closed(self):
        sample = "e" * 64
        self.b.save_evidence(self.original, self.sig, self.keys, {"created": True, "sample": sample})
        summary = self.verify("local")["latest"]
        self.assertTrue(summary["hasSample"])
        self.assertNotIn(sample, json.dumps(summary))
        self.assertEqual(self.trial.call_args.args[-1], sample)
        self.original.with_suffix(".evidence").write_bytes(b"changed")
        self.assertEqual(self.verify("local")["code"], "unverified")
        self.trial.assert_called_once()

    def test_invalid_copy_input_rejected_before_authorization(self):
        with patch.object(self.b, "authorized") as authorize:
            for extra in ({"copy": "other"}, {"jobId": "A" * 32}, {"path": "unexpected"}):
                payload = {"sessionKey": "", "copy": "offline", "jobId": self.job, **extra}
                result = self.b.handle(self.root, {}, self.keys, "backup-verify", StringIO(json.dumps(payload)))
                self.assertEqual(result["code"], "denied")
            authorize.assert_not_called()
