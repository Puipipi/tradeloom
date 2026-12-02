from django.core.management.base import BaseCommand

from workbench.customers.reminders import evaluate_all


class Command(BaseCommand):
    help = "Evaluate repeat-order reminders for active customer archives."

    def handle(self, *args, **options):
        evaluate_all()
