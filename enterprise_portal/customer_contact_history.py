"""Owner-entered communication directions. No inference from summaries or purchases."""
from django.utils import timezone

from .models import OwnerCustomerProfile


DIRECTIONS = {"": "方向未注明", "outbound": "我方联系", "inbound": "客户来信或来电"}


def record_direction(profile, entry, direction):
    # Caller holds the profile write lock. Annotations and the immutable log
    # commit together, with the original single revision increment.
    if direction:
        profile.details.setdefault("contact_directions", {})[str(entry.pk)] = direction
        profile.save(update_fields=["details"])


def reply_monitor(logs, history):
    """Read all event dates in the owner's merged family, not just the visible 50."""
    directions = dict(OwnerCustomerProfile.objects.filter(
        pk__in=logs.order_by().values("profile_id")
    ).values_list("pk", "details__contact_directions"))

    def direction(profile_id, pk):
        mapping = directions.get(profile_id)
        value = mapping.get(str(pk)) if isinstance(mapping, dict) else None
        return value if value in ("outbound", "inbound") else ""

    for entry in history:
        entry.direction_label = DIRECTIONS[direction(entry.profile_id, entry.pk)]

    latest = {}
    for pk, profile_id, day in logs.order_by().values_list("pk", "profile_id", "happened_on").iterator():
        key = direction(profile_id, pk)
        if key not in latest or day > latest[key]:
            latest[key] = day
    sent, received, unknown = (latest.get(key) for key in ("outbound", "inbound", ""))
    if not sent:
        status = "未登记我方联系，无法判断是否有回复"
    elif unknown and unknown >= max(sent, received or sent):
        status = "同期或之后有方向未注明的记录，请核对原文"
    elif received and received > sent:
        status = "上次我方联系后已有客户回应记录"
    elif received == sent:
        status = "同日双向沟通，先后顺序不明"
    else:
        status = "上次我方联系后尚无客户回应记录"
    return {
        "outbound": sent, "inbound": received, "unknown": unknown, "status": status,
        "elapsed": (timezone.localdate() - sent).days if sent else None,
    }
