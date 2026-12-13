import io
from unittest import TestCase
from unittest.mock import patch

from django.core.management.base import CommandError

from enterprise_portal.management.commands import prepare_enterprise_intake_and_migrate as startup_command


class FlushTrackingStream(io.StringIO):
    def __init__(self):
        super().__init__()
        self.flush_count = 0

    def flush(self):
        self.flush_count += 1
        super().flush()


class PrepareIntakeAndMigrateCommandTests(TestCase):
    def setUp(self):
        self.stdout = FlushTrackingStream()
        self.stderr = io.StringIO()
        self.command = startup_command.Command(stdout=self.stdout, stderr=self.stderr)

    def test_storage_preparation_flushes_exact_marker_before_normal_migration(self):
        calls = []

        def call_command(name, **options):
            calls.append((name, options))
            if name == "prepare_enterprise_intake":
                self.assertTrue(options["skip_checks"])
            elif name == "migrate":
                self.assertIn(startup_command.MIGRATION_PHASE_MARKER + "\n", self.stdout.getvalue())
                self.assertGreater(self.stdout.flush_count, 0)
                self.assertFalse(options["interactive"])
                self.assertFalse(options["skip_checks"])
            else:
                self.fail(f"Unexpected nested command: {name}")

        with patch.object(startup_command, "call_command", side_effect=call_command):
            self.command.handle(verbosity=1)

        self.assertEqual([name for name, _ in calls], ["prepare_enterprise_intake", "migrate"])
        self.assertEqual(self.stdout.getvalue().splitlines().count(startup_command.MIGRATION_PHASE_MARKER), 1)

    def test_intake_failure_never_marks_or_invokes_migration(self):
        calls = []

        def call_command(name, **_options):
            calls.append(name)
            raise OSError("synthetic storage failure")

        with patch.object(startup_command, "call_command", side_effect=call_command):
            with self.assertRaisesRegex(CommandError, "private workbook storage initialization failed"):
                self.command.handle(verbosity=1)

        self.assertEqual(calls, ["prepare_enterprise_intake"])
        self.assertNotIn(startup_command.MIGRATION_PHASE_MARKER, self.stdout.getvalue())

    def test_migration_failure_occurs_only_after_flushed_phase_marker(self):
        calls = []

        def call_command(name, **_options):
            calls.append(name)
            if name == "migrate":
                self.assertIn(startup_command.MIGRATION_PHASE_MARKER + "\n", self.stdout.getvalue())
                self.assertGreater(self.stdout.flush_count, 0)
                raise RuntimeError("synthetic migration failure")

        with patch.object(startup_command, "call_command", side_effect=call_command):
            with self.assertRaisesRegex(RuntimeError, "synthetic migration failure"):
                self.command.handle(verbosity=1)

        self.assertEqual(calls, ["prepare_enterprise_intake", "migrate"])
