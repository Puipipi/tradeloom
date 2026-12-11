"""Hourly checks for owners who explicitly enabled the Sitemap option."""
import logging
import threading
from datetime import timedelta

from django.db import close_old_connections, connections, transaction
from django.db.models import Q
from django.utils import timezone

from .models import EnterpriseOwnerSitemapMonitor
from .owner_sitemap_monitor import SitemapFailure, check
from .policy import is_enterprise_owner

_INTERVAL = timedelta(hours=1)
_WAKE_SECONDS = 60
_logger = logging.getLogger(__name__)


def _disable_ineligible(monitor):
    with transaction.atomic():
        current = EnterpriseOwnerSitemapMonitor.objects.select_for_update().filter(
            pk=monitor.pk, owner_id=monitor.owner_id, revision=monitor.revision,
            automatic_checks_enabled=True,
        ).first()
        if current:
            current.automatic_checks_enabled = False
            current.revision += 1
            current.save(update_fields=["automatic_checks_enabled", "revision", "updated_at"])


def run_due_checks(*, now=None, checker=None, is_stopping=None):
    """Run one due pass. Provider failures are recorded by the existing check service."""
    now = now or timezone.now()
    checker = checker or check
    due = EnterpriseOwnerSitemapMonitor.objects.filter(
        automatic_checks_enabled=True,
    ).filter(
        Q(last_checked_at__isnull=True) | Q(last_checked_at__lte=now - _INTERVAL),
    ).select_related("owner").order_by("last_checked_at", "created_at", "id")
    due = list(due)
    checked = failed = disabled = 0
    for monitor in due:
        if is_stopping and is_stopping():
            break
        try:
            if not is_enterprise_owner(monitor.owner):
                _disable_ineligible(monitor)
                disabled += 1
                continue
            checker(monitor.owner, monitor.pk, expected_revision=monitor.revision,
                    require_automatic=True)
            checked += 1
        except SitemapFailure:
            failed += 1
        except Exception:
            # Keep details out of logs; the site check already bounds its reads.
            _logger.warning("Scheduled Sitemap check failed.")
            failed += 1
    return {"checked": checked, "failed": failed, "disabled": disabled}


class OwnerSitemapScheduler:
    """One stoppable scheduler thread owned by the Waitress process."""

    def __init__(self, *, cycle=run_due_checks):
        self._cycle = cycle
        self._stop = threading.Event()

    def stop(self):
        self._stop.set()

    def run(self):
        while not self._stop.is_set():
            try:
                close_old_connections()
                self._cycle(is_stopping=self._stop.is_set)
            except Exception:
                _logger.warning("Scheduled Sitemap pass failed.")
            finally:
                connections.close_all()
            if self._stop.wait(_WAKE_SECONDS):
                break
