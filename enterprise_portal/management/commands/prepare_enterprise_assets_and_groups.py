from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Collect static assets and ensure default enterprise groups exist."
    # The two nested CLI commands each run their normal system checks. Avoid
    # adding a third pass for this orchestration command.
    requires_system_checks = ()

    def handle(self, *args, **options):
        verbosity = options["verbosity"]
        try:
            call_command(
                "collectstatic",
                interactive=False,
                verbosity=verbosity,
                skip_checks=False,
                stdout=self.stdout,
                stderr=self.stderr,
            )
        except Exception:
            raise CommandError("Enterprise static asset collection failed.", returncode=31) from None

        try:
            call_command(
                "configure_enterprise_groups",
                verbosity=verbosity,
                skip_checks=False,
                stdout=self.stdout,
                stderr=self.stderr,
            )
        except Exception:
            raise CommandError("Enterprise group setup failed.", returncode=32) from None
