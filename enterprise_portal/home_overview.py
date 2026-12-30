"""Compact owner dashboard for the existing authorized workbench overview."""
from datetime import timedelta
from decimal import InvalidOperation

from django.core.exceptions import ValidationError
from django.db.models import Count, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import TradeOrder, TradeStep
from .trade_contacts import overview as journey_overview
from .trade_forms import SECTIONS


def delivery_window(owner, today):
    """Match the delivery flags in trade_risks.assess without replaying every order."""
    # state() reads the last step of each kind by ID. Apply the predicate
    # after selecting that row so a superseded milestone cannot win.
    steps = TradeStep.objects.filter(order_id=OuterRef("pk")).order_by("-pk")

    def latest_matches(kind, condition):
        latest = steps.filter(kind=kind).values(matches=condition)[:1]
        return Coalesce(Subquery(latest), False)

    # Match assess()'s truth test on the latest JSON value, including legacy
    # empty values. A nonempty contract can still have an unknown amount.
    empty_contract = Q(details=None) | Q(details__in=[{}, [], "", False, 0, 0.0, -0.0])
    signed = latest_matches("contract", ~empty_contract)
    sailed = latest_matches("ship", Q(details__stage__in=("已出运", "已交提单副本")))
    return TradeOrder.objects.filter(
        signed, ~sailed, owner=owner, due__lte=today + timedelta(days=7),
    ).aggregate(
        reached=Count("pk", filter=Q(due__lte=today)),
        upcoming=Count("pk", filter=Q(due__gt=today)),
    )


def owner_overview(owner):
    from .currency_watch import watch_rows
    from .deadlines import today as local_day
    try:
        journey = journey_overview(owner)
    except InvalidOperation:
        # A nonnumeric historical amount can prevent the order projection itself.
        return {"today": timezone.localdate(), "unavailable": True}
    journey["rate_hits"] = [row for row in watch_rows(owner, local_day()) if row["hit"]]
    for order in journey["recent"]:
        if order.outstanding is None:
            continue
        # The order projection defaults a missing amount to zero. Reuse its
        # prefetched steps and the contract form's rules before displaying a balance.
        contract = next(row.details for row in reversed(order.steps.all()) if row.kind == "contract")
        try:
            SECTIONS["contract"][1]["amount"].clean(contract.get("amount"))
        except ValidationError:
            order.outstanding = None
            order.reminder = "合同总额待核对，暂不显示余额。"
            continue
        if order.outstanding < 0:
            order.excess = -order.outstanding
    today = timezone.localdate()
    return {**journey, "today": today, "delivery": delivery_window(owner, today)}
