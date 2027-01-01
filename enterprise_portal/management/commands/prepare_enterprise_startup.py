"""Reuse Django setup for the two consecutive local desktop preparation commands."""

from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import connections


PAGES_PHASE_MARKER = "TL_ENTERPRISE_STARTUP_PHASE:PAGES"


class Command(BaseCommand):
    help = "Prepare enterprise data and pages for the desktop launcher."
    # The child commands retain the checks on migrate, collectstatic and groups.
    requires_system_checks = ()

    def handle(self, *args, **options):
        settings = dict(verbosity=options["verbosity"], stdout=self.stdout, stderr=self.stderr)
        call_command("prepare_enterprise_intake_and_migrate", **settings)
        # From here on, a failure must never cause a database migration retry.
        self.stdout.write(PAGES_PHASE_MARKER)
        self.stdout.flush()
        connections.close_all()
        call_command("prepare_enterprise_assets_and_groups", **settings)
