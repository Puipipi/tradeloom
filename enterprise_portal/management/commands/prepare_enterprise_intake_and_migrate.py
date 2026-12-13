"""Prepare private intake storage, then run the normal Django migration command."""

from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError


MIGRATION_PHASE_MARKER = "TL_ENTERPRISE_STARTUP_PHASE:MIGRATION"


class Command(BaseCommand):
    help = "Validate private intake storage, mark migration phase, then run normal migrations."
    # The nested intake command opts out of checks; migrate retains its usual checks.
    requires_system_checks = ()

    def handle(self, *args, **options):
        verbosity = options["verbosity"]
        try:
            call_command(
                "prepare_enterprise_intake",
                skip_checks=True,
                verbosity=verbosity,
                stdout=self.stdout,
                stderr=self.stderr,
            )
        except Exception:
            raise CommandError("Enterprise private workbook storage initialization failed.") from None

        self.stdout.write(MIGRATION_PHASE_MARKER)
        self.stdout.flush()
        call_command(
            "migrate",
            interactive=False,
            skip_checks=False,
            verbosity=verbosity,
            stdout=self.stdout,
            stderr=self.stderr,
        )
