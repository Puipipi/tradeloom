"""Owner-private repeat-order forecasting over freshly validated workbook events."""
import hashlib
import json
from datetime import date, timedelta
from uuid import uuid4

from django.db import IntegrityError, transaction
from django.db.models import Count, OuterRef, Prefetch, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from workbench.customers.service import (
    FOLLOWUP_RULE_ID, FOLLOWUP_RULE_VERSION, FOLLOWUP_MIN_ORDER_COUNT,
    FOLLOWUP_THRESHOLD_MULTIPLIER, _followup_result, _order_facts, _decimal_text,
    CustomerError,
)
from workbench.models import Customer, CustomerAlias, CustomerEvent, CustomerPrediction, IntakeCandidate

from .customer_evidence import (
    CustomerEvidenceError, _owned_profile_source, _validated_field_value, _require_owner,
)
from .models import (
    OwnerCustomerFollowupAction, OwnerCustomerFollowupActionDecision,
    OwnerCustomerFollowupOutcome, OwnerCustomerFollowupPrediction, OwnerCustomerProfile,
)
from .workbook_customer_sources import PRIVATE, customer_eligibility


def _verified_events(owner, customer_id, as_of):
    if type(as_of) is not date or as_of > timezone.localdate():
        raise CustomerError("invalid_evaluation_date", 400)
    rows = CustomerEvent.objects.filter(
        customer_id=customer_id, occurred_on__lte=as_of,
        event_type__in=(CustomerEvent.Kind.ORDER, CustomerEvent.Kind.INQUIRY),
        alias__decision=CustomerAlias.Decision.CONFIRMED,
        alias__customer_id=customer_id, source_candidate__candidate_type=PRIVATE,
        source_candidate__in=IntakeCandidate.objects.filter(customer_eligibility(owner.pk)).values("pk"),
    ).order_by("occurred_on", "created_at", "id")
    valid, failed = [], []
    for row in rows:
        try:
            event, candidate, workbook, mapping, snapshot, refs = _owned_profile_source(owner.pk, customer_id, row.pk)
        except CustomerEvidenceError:
            failed.append(row.pk)
            continue
        item = {
            "event": event, "candidate": candidate, "workbook": workbook, "mapping": mapping,
            "snapshot": snapshot, "row_refs": refs,
            "order_reference": _validated_field_value(candidate, snapshot, "document_reference")
                if event.event_type == CustomerEvent.Kind.ORDER else "",
        }
        valid.append(item)
    return valid, failed


def _deduped_orders(valid, *, through=None):
    groups = {}
    for item in valid:
        event = item["event"]
        if through is not None and event.occurred_on > through:
            continue
        if event.event_type != CustomerEvent.Kind.ORDER or not item["order_reference"]:
            continue
        groups.setdefault(item["order_reference"], []).append(item)
    orders, ambiguous = [], []
    for ref, entries in groups.items():
        dates = {entry["event"].occurred_on for entry in entries}
        if len(dates) != 1:
            ambiguous.append(ref)
            continue
        picked = entries[0]
        orders.append(picked)
    orders.sort(key=lambda item: (item["event"].occurred_on, item["event"].pk))
    return orders, ambiguous


def _frozen_order(item):
    event = item["event"]
    refs = [{
        "source_id": str(ref["source_id"]), "snapshot_id": str(ref["snapshot_id"]),
        "source_sha256": ref["source_sha256"], "sheet_index": ref["sheet_index"],
        "coordinate": ref["coordinate"],
    } for ref in item["row_refs"]]
    return {
        "event_id": event.pk, "date": event.occurred_on.isoformat(), "order_reference": item["order_reference"],
        "candidate_id": str(item["candidate"].pk), "workbook_id": str(item["workbook"].pk),
        "mapping_id": str(item["mapping"].pk), "snapshot_id": str(item["snapshot"].pk),
        "source_sha256": item["candidate"].source_sha256, "row_refs": refs,
    }


def _canonical_hash(payload):
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def owner_customer_followup_context(user, customer_id):
    """Expose only this owner's predictions/actions on the normal customer detail page."""
    _require_owner(user)
    decisions = OwnerCustomerFollowupActionDecision.objects.filter(owner=user).order_by("created_at", "id")
    latest = decisions.filter(action_id=OuterRef("pk")).order_by("-created_at", "-id").values("status")[:1]
    rows = (OwnerCustomerFollowupAction.objects.filter(owner=user, customer_id=customer_id)
            .annotate(current_status=Coalesce(Subquery(latest), "status"))
            .order_by("-created_at", "-id"))
    pending = Q(current_status__in=("suggested", "accepted"))
    history_ids = rows.exclude(pending).values("id")[:30]
    actions = list(rows.filter(pending | Q(id__in=Subquery(history_ids)))
                   .select_related("prediction").prefetch_related(
                       Prefetch("decisions", queryset=decisions, to_attr="owner_decision_rows"),
                   ))
    for action in actions:
        history = action.owner_decision_rows
        decision = history[-1] if history else None
        action.display_status = decision.status if decision else action.status
        action.display_label = action.get_status_display() if not decision else decision.get_status_display()
        action.status = action.display_status
        action.label = action.display_label
        action.decision_history = history
    actions.sort(key=lambda action: action.status not in ("suggested", "accepted"))
    predictions = list(OwnerCustomerFollowupPrediction.objects.filter(owner=user, customer_id=customer_id)
                       .select_related("outcome_record").order_by("-predicted_on", "-created_at")[:30])
    labels = {
        CustomerPrediction.Result.RECOMMENDED: "建议负责人复核",
        CustomerPrediction.Result.NOT_RECOMMENDED: "暂不建议",
        CustomerPrediction.Result.INSUFFICIENT_DATA: "数据不足",
    }
    for prediction in predictions:
        prediction.result_label = labels.get(prediction.result, "未知")
        prediction.silence_days = prediction.input_snapshot.get("silence_days")
        prediction.threshold_days = prediction.input_snapshot.get("rule", {}).get("threshold_days")
        if hasattr(prediction, "outcome_record"):
            prediction.outcome_label = prediction.outcome_record.get_outcome_display()
        else:
            prediction.outcome_label = "等待观察"
    from .policy import capability_policy
    return {"actions": actions, "predictions": predictions,
            "owner_followup_enabled": capability_policy(user)["customer_action_decide"]}


def owner_open_followup_counts(user, customer_ids):
    latest = OwnerCustomerFollowupActionDecision.objects.filter(
        owner=user, action_id=OuterRef("pk"),
    ).order_by("-created_at", "-id").values("status")[:1]
    rows = OwnerCustomerFollowupAction.objects.filter(
        owner=user, customer_id__in=customer_ids,
    ).annotate(current_status=Coalesce(Subquery(latest), "status"))
    counts = dict(rows.filter(current_status__in=(OwnerCustomerFollowupAction.Status.SUGGESTED,
                                                  OwnerCustomerFollowupAction.Status.ACCEPTED))
                  .values("customer_id").annotate(total=Count("pk")).values_list("customer_id", "total"))
    return {customer_id: counts.get(customer_id, 0) for customer_id in customer_ids}


def _compute(owner, customer_id, as_of):
    customer = Customer.objects.filter(pk=customer_id, merged_into__isnull=True).first()
    if customer is None:
        raise CustomerError("customer_changed", 409)
    valid, failed = _verified_events(owner, customer_id, as_of)
    orders, ambiguous = _deduped_orders(valid)
    event_rows = [item["event"] for item in orders]
    facts = _order_facts(event_rows, as_of)
    result, threshold = _followup_result(facts["order_count"], facts["interval_value"], facts["silence_value"])
    coverage_date = max((item["event"].occurred_on for item in valid), default=None)
    payload = {
        "owner_id": str(owner.pk), "customer_id": customer.pk, "predicted_on": as_of.isoformat(),
        "rule": {"id": FOLLOWUP_RULE_ID, "version": FOLLOWUP_RULE_VERSION,
                 "minimum_order_count": FOLLOWUP_MIN_ORDER_COUNT,
                 "threshold_multiplier": str(FOLLOWUP_THRESHOLD_MULTIPLIER),
                 "threshold_days": _decimal_text(threshold), "horizon_days": 30,
                 "comparison": "silence_days > median_interval_days * 1.5"},
        "orders": [_frozen_order(item) for item in orders],
        "order_count": facts["order_count"], "median_interval_days": _decimal_text(facts["interval_value"]),
        "silence_days": _decimal_text(facts["silence_value"]),
        "observation_end": coverage_date.isoformat() if coverage_date else None,
        "ambiguous_order_references": sorted(ambiguous), "unassigned_event_count": len(failed),
    }
    identity_inputs = {
        key: payload[key] for key in (
            "owner_id", "customer_id", "predicted_on", "rule", "orders", "order_count",
            "median_interval_days", "silence_days",
        )
    }
    return customer, result, payload, _canonical_hash(identity_inputs), orders


def evaluate_owner_silence_followup(user, customer_id, as_of=None, *, require_minimum_verified_orders=False):
    _require_owner(user)
    as_of = as_of or timezone.localdate()
    customer, result, snapshot, inputs_hash, orders = _compute(user, customer_id, as_of)
    if require_minimum_verified_orders and len(orders) < FOLLOWUP_MIN_ORDER_COUNT:
        return None, None
    try:
        with transaction.atomic():
            prediction, _ = OwnerCustomerFollowupPrediction.objects.get_or_create(
                owner=user, customer=customer, rule_version=FOLLOWUP_RULE_VERSION,
                predicted_on=as_of, inputs_hash=inputs_hash,
                defaults={"horizon_days": 30, "rule_id": FOLLOWUP_RULE_ID, "result": result,
                          "input_snapshot": snapshot},
            )
            action = None
            if result == CustomerPrediction.Result.RECOMMENDED and not OwnerCustomerProfile.objects.filter(
                    Q(archived=True) | Q(status="blacklist"), owner=user, customer=customer).exists():
                suggestion = (f"复核是否需要跟进：截至 {as_of.isoformat()}，已有 {snapshot['order_count']} 笔不同订单；"
                              f"沉默 {snapshot['silence_days']} 天，历史间隔中位数 {snapshot['median_interval_days']} 天。")
                digest = _canonical_hash({"prediction": str(prediction.pk), "suggestion": suggestion})
                action, _ = OwnerCustomerFollowupAction.objects.get_or_create(
                    owner=user, prediction=prediction,
                    defaults={"customer": customer, "suggestion": suggestion,
                              "due_on": as_of + timedelta(days=7), "request_key": f"prediction:{prediction.pk}",
                              "payload_digest": digest},
                )
            return prediction, action
    except IntegrityError:
        prediction = OwnerCustomerFollowupPrediction.objects.filter(
            owner=user, customer=customer, rule_version=FOLLOWUP_RULE_VERSION,
            predicted_on=as_of, inputs_hash=inputs_hash,
        ).first()
        if prediction is None:
            raise CustomerError("prediction_conflict", 409) from None
        return prediction, OwnerCustomerFollowupAction.objects.filter(owner=user, prediction=prediction).first()


def owner_followup_backtest(user, customer_id, start, end, step_days=30):
    _require_owner(user)
    if (type(start) is not date or type(end) is not date or start > end or end > timezone.localdate()
            or type(step_days) is not int or not 1 <= step_days <= 366
            or (end - start).days // step_days + 2 > 100):
        raise CustomerError("invalid_backtest_range")
    if not Customer.objects.filter(pk=customer_id, merged_into__isnull=True).exists():
        raise CustomerError("customer_changed", 409)
    valid, failed = _verified_events(user, customer_id, timezone.localdate())
    coverage = max((item["event"].occurred_on for item in valid), default=None)
    dates, cursor = [], start
    while cursor <= end:
        dates.append(cursor)
        cursor += timedelta(days=step_days)
    if dates[-1] != end: dates.append(end)
    rows = []
    for cutoff in dates:
        past, _ = _deduped_orders(valid, through=cutoff)
        facts = _order_facts([item["event"] for item in past], cutoff)
        result, threshold = _followup_result(facts["order_count"], facts["interval_value"], facts["silence_value"])
        horizon_end = cutoff + timedelta(days=30)
        horizon_orders, _ = _deduped_orders(valid, through=min(horizon_end, timezone.localdate()))
        next_order = next((item for item in horizon_orders if cutoff < item["event"].occurred_on <= horizon_end), None)
        if next_order:
            outcome = "order_placed"
        elif coverage and coverage >= horizon_end:
            outcome = "no_order"
        else:
            outcome = "censored"
        rows.append({"as_of": cutoff.isoformat(), "result": result, "order_count": facts["order_count"],
                     "silence_days": _decimal_text(facts["silence_value"]),
                     "threshold_days": _decimal_text(threshold), "horizon_end": horizon_end.isoformat(),
                     "outcome": outcome, "next_order_event_id": next_order["event"].pk if next_order else None,
                     "input_event_ids": facts["order_ids"]})
    recommended = [row for row in rows if row["result"] == CustomerPrediction.Result.RECOMMENDED]
    resolved = [row for row in recommended if row["outcome"] != "censored"]
    hits = [row for row in resolved if row["outcome"] == "order_placed"]
    return {"customer_id": customer_id, "rule_id": FOLLOWUP_RULE_ID, "rule_version": FOLLOWUP_RULE_VERSION,
            "horizon_days": 30, "analysis_boundary": "descriptive_backtest_not_causal",
            "coverage_end": coverage.isoformat() if coverage else None, "rows": rows,
            "summary": {"evaluation_count": len(rows), "recommended_count": len(recommended),
                        "resolved_recommendation_count": len(resolved), "order_placed_count": len(hits),
                        "hit_rate": str(len(hits) / len(resolved)) if resolved else None,
                        "censored_count": sum(row["outcome"] == "censored" for row in rows),
                        "insufficient_data_count": sum(row["result"] == CustomerPrediction.Result.INSUFFICIENT_DATA for row in rows)},
            "unassigned_event_count": len(failed)}


def reconcile_owner_followup_outcomes(user, customer_id, as_of=None):
    _require_owner(user)
    as_of = as_of or timezone.localdate()
    if not Customer.objects.filter(pk=customer_id, merged_into__isnull=True).exists():
        raise CustomerError("customer_changed", 409)
    valid, _ = _verified_events(user, customer_id, as_of)
    coverage = max((item["event"].occurred_on for item in valid), default=None)
    resolved = 0
    pending = list(OwnerCustomerFollowupPrediction.objects.filter(owner=user, customer_id=customer_id)
                   .exclude(outcome_record__isnull=False).order_by("predicted_on", "created_at"))
    for prediction in pending:
        # A prediction is reconcilable only while its frozen input order bindings remain exact.
        try:
            _, _, _, frozen_hash, _ = _compute(user, customer_id, prediction.predicted_on)
        except CustomerError:
            continue
        if frozen_hash != prediction.inputs_hash:
            continue
        horizon_end = prediction.predicted_on + timedelta(days=prediction.horizon_days)
        horizon_orders, _ = _deduped_orders(valid, through=horizon_end)
        matching = next((item for item in horizon_orders
                         if prediction.predicted_on < item["event"].occurred_on <= horizon_end), None)
        if matching:
            outcome, event = OwnerCustomerFollowupOutcome.Outcome.ORDER_PLACED, matching["event"]
        elif coverage and coverage >= horizon_end and as_of >= horizon_end:
            outcome, event = OwnerCustomerFollowupOutcome.Outcome.NO_ORDER, None
        else:
            continue
        OwnerCustomerFollowupOutcome.objects.get_or_create(
            prediction=prediction, defaults={"owner": user, "customer_id": customer_id,
                "outcome": outcome, "resolved_on": as_of, "event": event,
                "frozen_event_id": event.pk if event else ""},
        )
        resolved += 1
    return {"resolved_count": resolved,
            "pending_count": OwnerCustomerFollowupPrediction.objects.filter(owner=user, customer_id=customer_id)
                .exclude(outcome_record__isnull=False).count()}


def transition_owner_followup_action(user, customer_id, action_id, expected_status, decision, request_key, note=""):
    _require_owner(user)
    target = {"accept": OwnerCustomerFollowupAction.Status.ACCEPTED,
              "complete": OwnerCustomerFollowupAction.Status.COMPLETED,
              "dismiss": OwnerCustomerFollowupAction.Status.DISMISSED}.get(decision)
    if (not target or not isinstance(note, str) or len(note) > 500
            or not isinstance(request_key, str) or not request_key or len(request_key) > 64):
        raise CustomerError("invalid_action_decision", 400)
    with transaction.atomic():
        action = OwnerCustomerFollowupAction.objects.select_for_update().filter(
            owner=user, customer_id=customer_id, pk=action_id,
        ).first()
        if action is None: raise CustomerError("action_not_found", 404)
        replay = OwnerCustomerFollowupActionDecision.objects.filter(owner=user, request_key=request_key).first()
        if replay is not None:
            if (replay.action_id != action.pk or replay.expected_status != expected_status
                    or replay.status != target or replay.note != note):
                raise CustomerError("idempotency_conflict", 409)
            return action, replay
        try:
            _, _, _, frozen_hash, _ = _compute(user, customer_id, action.prediction.predicted_on)
        except CustomerError:
            raise CustomerError("prediction_stale", 409) from None
        if frozen_hash != action.prediction.inputs_hash:
            raise CustomerError("prediction_stale", 409)
        latest = action.decisions.filter(owner=user).order_by("-created_at", "-id").first()
        current = latest.status if latest else action.status
        if current != expected_status: raise CustomerError("action_changed", 409)
        allowed = {"suggested": {"accept", "dismiss"}, "accepted": {"complete", "dismiss"}}
        if decision not in allowed.get(current, set()): raise CustomerError("invalid_action_transition", 409)
        row, created = OwnerCustomerFollowupActionDecision.objects.get_or_create(
            owner=user, request_key=request_key,
            defaults={"action": action, "expected_status": current, "status": target, "note": note},
        )
        if not created and (row.action_id != action.pk or row.status != target or row.note != note):
            raise CustomerError("idempotency_conflict", 409)
        return action, row
