"""Desktop web host reminder sweep; checks also run on archive access."""
import logging
from threading import Thread
from time import sleep

from django.db import DatabaseError, close_old_connections

from workbench.models import Customer
from .profile import auto_followup
from .service import CustomerError


def evaluate_all():
    for customer_id in Customer.objects.filter(merged_into__isnull=True).values_list("pk", flat=True).iterator():
        try:
            auto_followup(customer_id)
        except CustomerError:
            logging.getLogger(__name__).exception("Customer reminder evaluation failed for %s", customer_id)


def _run():
    while True:
        try:
            evaluate_all()
        except DatabaseError:
            logging.getLogger(__name__).exception("Customer reminders will retry on the next sweep")
        finally:
            close_old_connections()
        sleep(3600)


def start_desktop_reminders():
    Thread(target=_run, name="customer-reminders", daemon=True).start()
