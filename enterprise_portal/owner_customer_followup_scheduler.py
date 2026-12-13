"""Bounded hourly owner-private repeat-order evaluation for the managed host."""
import logging
import threading
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connections, transaction
from django.db.models import F, Q
from django.utils import timezone

from workbench.models import Customer, CustomerAlias, CustomerEvent

from .customer_followups import evaluate_owner_silence_followup, reconcile_owner_followup_outcomes
from .policy import capability_policy, is_enterprise_owner
from .workbook_customer_sources import PRIVATE

_INTERVAL = timedelta(hours=1)
_INITIAL_DELAY_SECONDS = 15
_MAX_PAIRS_PER_CYCLE = 50
_BATCH_YIELD_SECONDS = 0.05
_MAX_STOP_SECONDS = 30
_logger = logging.getLogger(__name__)


def _candidate_pairs(as_of, after=None):
    """Return only pairs with a plausible private order reference and confirmed alias."""
    pairs = CustomerEvent.objects.filter(
        event_type=CustomerEvent.Kind.ORDER,
        occurred_on__lte=as_of,
        alias__decision=CustomerAlias.Decision.CONFIRMED,
        alias__customer_id=F("customer_id"),
        customer__merged_into__isnull=True,
        source_candidate__candidate_type=PRIVATE,
        source_candidate__workbook_customer_handoff__candidate_id=F("source_candidate_id"),
        source_candidate__workbook_customer_handoff__source__mapping__workbook__owner__is_active=True,
        source_candidate__typed_payload__fields__document_reference__0__state="present",
        source_candidate__typed_payload__fields__document_reference__0__type="text",
    ).exclude(
        source_candidate__typed_payload__fields__document_reference__0__value="",
    ).annotate(
        owner_scope_id=F("source_candidate__workbook_customer_handoff__source__mapping__workbook__owner_id"),
    ).values_list("owner_scope_id", "customer_id").distinct().order_by("owner_scope_id", "customer_id")
    if after is not None:
        owner_id, customer_id = after
        pairs = pairs.filter(Q(owner_scope_id__gt=owner_id) | Q(owner_scope_id=owner_id, customer_id__gt=customer_id))
    return pairs


def _fresh_eligible_owner(owner_id):
    owner = get_user_model().objects.filter(pk=owner_id, is_active=True).first()
    if owner is None or not is_enterprise_owner(owner):
        return None
    if not capability_policy(owner)["customer_action_decide"]:
        return None
    return owner


def _evaluate_pair(owner_id, customer_id, as_of, is_stopping):
    if is_stopping():
        return "stopped"
    try:
        with transaction.atomic():
            customer = Customer.objects.select_for_update(skip_locked=True).filter(
                pk=customer_id, merged_into__isnull=True,
            ).first()
            if customer is None:
                if Customer.objects.filter(pk=customer_id, merged_into__isnull=True).exists():
                    return "busy_customer"
                return "stale_customer"
            if is_stopping():
                return "stopped"
            owner = _fresh_eligible_owner(owner_id)
            if owner is None:
                return "permission_revoked"
            prediction, _action = evaluate_owner_silence_followup(
                owner, customer.pk, as_of, require_minimum_verified_orders=True,
            )
            if prediction is None:
                return "insufficient_verified_orders"
            reconcile_owner_followup_outcomes(owner, customer.pk, as_of)
            return "evaluated"
    except Exception:
        # Keep source details, account identifiers and payloads out of service logs.
        _logger.warning("Scheduled owner follow-up evaluation failed.")
        return "failed"


def run_due_followups(*, now=None, after=None, is_stopping=None, batch_size=_MAX_PAIRS_PER_CYCLE):
    """Evaluate one current-date, deterministic bounded batch; duplicates are service-idempotent."""
    as_of = now or timezone.localdate()
    if type(as_of) is not date or type(batch_size) is not int or not 1 <= batch_size <= _MAX_PAIRS_PER_CYCLE:
        raise ValueError("invalid follow-up scheduler batch")
    stop = is_stopping or (lambda: False)
    query = _candidate_pairs(as_of, after)
    candidates = list(query[:batch_size + 1])
    wrapped = False
    if after is not None and not candidates:
        candidates = list(_candidate_pairs(as_of)[:batch_size + 1])
        wrapped = True
    more = len(candidates) > batch_size
    selected = candidates[:batch_size]
    counts = {"evaluated": 0, "insufficient_verified_orders": 0, "permission_revoked": 0,
              "stale_customer": 0, "busy_customer": 0, "failed": 0, "stopped": 0}
    for owner_id, customer_id in selected:
        if stop():
            counts["stopped"] += len(selected) - sum(counts.values())
            break
        status = _evaluate_pair(owner_id, customer_id, as_of, stop)
        counts[status] += 1
        if status == "stopped":
            break
    next_cursor = selected[-1] if more and selected else None
    return {**counts, "candidate_count": len(selected), "as_of": as_of.isoformat(),
            "next_cursor": next_cursor, "wrapped": wrapped}


class OwnerCustomerFollowupScheduler:
    """A stoppable worker thread owned by the enterprise Waitress process."""

    def __init__(self, *, cycle=run_due_followups):
        self._cycle = cycle
        self._stop = threading.Event()
        self._cursor = None

    def stop(self):
        self._stop.set()

    def run(self):
        if self._stop.wait(_INITIAL_DELAY_SECONDS):
            return
        while not self._stop.is_set():
            as_of = timezone.localdate()
            while not self._stop.is_set():
                try:
                    close_old_connections()
                    result = self._cycle(
                        now=as_of,
                        after=self._cursor,
                        is_stopping=self._stop.is_set,
                        batch_size=_MAX_PAIRS_PER_CYCLE,
                    )
                    processed = result.get("candidate_count", 0)
                    self._cursor = result.get("next_cursor")
                    if processed == 0:
                        self._cursor = None
                        break
                except Exception:
                    # A failed batch does not prevent later due batches from running.
                    _logger.warning("Scheduled owner follow-up batch failed.")
                    self._cursor = None
                    break
                finally:
                    connections.close_all()
                if not self._cursor or self._stop.wait(_BATCH_YIELD_SECONDS):
                    break
            if self._stop.wait(_INTERVAL.total_seconds()):
                break


MAX_FOLLOWUP_STOP_SECONDS = _MAX_STOP_SECONDS
