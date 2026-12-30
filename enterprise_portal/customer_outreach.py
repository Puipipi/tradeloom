"""Owner-private outreach preferences for the canonical customer, not permission to send."""
from datetime import date,datetime,time,timedelta,timezone as dt_timezone
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from .models import OwnerCustomerProfile
from .customer_breaks import break_periods, candidate_days, customer_zone, upcoming_break


STOP = Q(status=OwnerCustomerProfile.Status.BLACKLIST) | Q(details__outreach="stop")


def paused_profiles(owner):
    return OwnerCustomerProfile.objects.filter(owner=owner).filter(
        Q(archived=True) | STOP | Q(details__outreach_after__gt=timezone.localdate().isoformat()))


def pending_stops(owner, customer_id, profile):
    """Only an explicit review on this canonical profile can clear a merged stop."""
    from .customer_insights import _family_ids
    old = OwnerCustomerProfile.objects.filter(
        STOP, owner=owner, customer_id__in=_family_ids(customer_id), customer__merged_into__isnull=False
    ).values_list("pk", flat=True)
    reviewed = profile.details.get("reviewed_stops", []) if profile else []
    return sorted(set(old).difference(reviewed))


def paused_customers(owner):
    """Batch the same rule for directories, the reorder queue and the agenda."""
    from workbench.models import Customer
    profiles = OwnerCustomerProfile.objects.filter(owner=owner)
    old = profiles.filter(STOP, customer__merged_into__isnull=False)
    roots = dict(old.values_list("pk", "customer__merged_into_id"))
    seen = set()
    while frontier := set(roots.values()) - seen:
        seen.update(frontier)
        parents = dict(Customer.objects.filter(pk__in=frontier, merged_into__isnull=False)
                       .values_list("pk", "merged_into_id"))
        if not parents:
            break
        roots = {pk: parents.get(root, root) for pk, root in roots.items()}
    reviewed = dict(profiles.filter(customer_id__in=set(roots.values()))
                    .values_list("customer_id", "details__reviewed_stops"))
    inherited = {root for pk, root in roots.items() if pk not in (reviewed.get(root) or [])}
    return Q(customer_id__in=paused_profiles(owner).values("customer_id")) | Q(customer_id__in=inherited)


def customer_paused(owner, customer_id):
    current = OwnerCustomerProfile.objects.filter(owner=owner, customer_id=customer_id).first()
    return bool(paused(current) or waiting_until(current) or pending_stops(owner, customer_id, current))


def paused(profile):
    return bool(profile and (profile.archived or profile.status==OwnerCustomerProfile.Status.BLACKLIST
                             or profile.details.get("outreach")=="stop"))


def refresh_interval(profile,day=None):
    """Called under the profile write lock, including when a past conversation is entered late."""
    gap=profile.details.get("contact_gap")
    profile.details.pop("outreach_after",None)
    if not gap:
        return None
    last=profile.communications.values_list("happened_on",flat=True).first() if profile.pk else None
    latest=max((d for d in (day,last) if d),default=None)
    if not latest:
        return None
    earliest=latest+timedelta(days=gap)
    profile.details["outreach_after"]=earliest.isoformat()
    return earliest


def waiting_until(profile):
    if not profile or paused(profile) or not profile.details.get("outreach_after"):
        return None
    earliest=date.fromisoformat(profile.details["outreach_after"])
    return earliest if earliest>timezone.localdate() else None


_CALL_MINUTES = 15


def contact_windows(profile,latest,now):
    """Read-only local times. Never guess a zone from country, language or address."""
    if not profile or paused(profile):
        return None
    name=profile.details.get("timezone","")
    try:
        zone=customer_zone(name)
    except (ValueError,ZoneInfoNotFoundError,OSError):
        return {"note":"请在客户档案填写城市时区，例如 America/New_York、Europe/London、America/Sao_Paulo。"}
    at=profile.details.get("local_time") or "09:00"
    weekdays=profile.details.get("contact_days") or "12345"
    beijing=ZoneInfo("Asia/Shanghai")
    earliest=max(d for d in (now.astimezone(beijing).date(),waiting_until(profile),
                             latest.next_follow_up_on if latest else None) if d)
    if earliest.year>=9999:
        return {"note":"请核对下次跟进日期。"}
    base=datetime.combine(earliest,time(),beijing).astimezone(zone).date()
    seen=[]
    try:
        breaks = break_periods(profile.details.get("contact_breaks", ""))
    except ValidationError:
        return {"note": "请先核对客户档案里的休假日期，暂不推荐联系时间。"}
    for day in candidate_days(base, breaks):
        if str(day.isoweekday()) not in weekdays:
            continue
        local=datetime.combine(day,time.fromisoformat(at),zone)
        cn=local.astimezone(beijing)
        # A skipped clock time fails to round-trip. Do not choose a side of an ambiguous fold.
        if (cn<=now or cn.date()<earliest or local.utcoffset()!=local.replace(fold=1).utcoffset()
                or cn.astimezone(zone).replace(tzinfo=None)!=local.replace(tzinfo=None)):
            continue
        # The whole reminder must fit the customer's days and breaks. Exclude the
        # end instant and measure elapsed time in UTC across offset changes.
        last = cn.astimezone(dt_timezone.utc) + timedelta(minutes=_CALL_MINUTES, microseconds=-1)
        last_day = last.astimezone(zone).date()
        if last_day != day and (str(last_day.isoweekday()) not in weekdays or
                                any(first <= last_day <= end for first, end in breaks)):
            continue
        seen.append(dict(local=local.strftime("%Y-%m-%d %H:%M"),day="一二三四五六日"[day.weekday()],
                         cn=cn.strftime("%Y-%m-%d %H:%M"),utc=utc_stamp(cn)))
        if len(seen)==3:
            break
    token=uuid5(NAMESPACE_URL,f"tradeloom:customer:{profile.customer_id}:{profile.pk}").hex[:10].upper()
    return dict(zone=name,windows=seen,at=at,weekdays=weekdays,code=token,
                has_breaks=bool(breaks), closure=upcoming_break(profile.details, now))


def utc_stamp(instant):
    return instant.astimezone(dt_timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def calendar_file(profile,latest,requested,now):
    """Use server-computed UTC times only. No customer identity, invitees or calendar writes."""
    from django.http import HttpResponse
    options=contact_windows(profile,latest,now)
    if not options or not any(slot["utc"]==requested for slot in options.get("windows",())):
        return HttpResponse("联系时段已变动或已停联，请返回并刷新客户档案。",status=409)
    code=options["code"]
    uid=uuid5(NAMESPACE_URL,f"tradeloom:call:{code}:{requested}")
    rows=["BEGIN:VCALENDAR","VERSION:2.0","PRODID:-//TradeLoom//Follow Up//ZH","BEGIN:VEVENT",
          f"UID:{uid}@tradeloom.invalid","DTSTAMP:"+utc_stamp(now),"DTSTART:"+requested,f"DURATION:PT{_CALL_MINUTES}M",
          "CLASS:PRIVATE","TRANSP:TRANSPARENT",f"SUMMARY:织贸 · 回访核对 {code}",
          "BEGIN:VALARM","ACTION:DISPLAY","TRIGGER:PT0M","DESCRIPTION:先核对档案与停联设置",
          "END:VALARM","END:VEVENT","END:VCALENDAR",""]
    response=HttpResponse("\r\n".join(rows).encode(),content_type="text/calendar; charset=utf-8")
    response["Content-Disposition"]=f'attachment; filename="follow-up-{code}.ics"'
    response["X-Content-Type-Options"]="nosniff"
    return response
