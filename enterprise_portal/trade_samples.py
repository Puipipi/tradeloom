"""Sample revisions are per order, style and sample number. Never post money here."""
from collections import defaultdict
from hashlib import sha256
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from itertools import groupby

from django.core.exceptions import ValidationError
from django.utils import timezone

from .trade_buyer import buyer_boundary, buyer_changes


# Only this reviewed wording and the operator's designated checkpoint are shared.
# Snapshot the text on each proof, so later template edits cannot rewrite history.
PROOF_FINDINGS = {
    "weave": "布料稀：对照封样核查织物密度和透底",
    "edge": "拷边稀：逐段核对拷边针距和漏针",
    "print": "图案被切：核对缩菲林复样，裁切后图案须完整",
    "coil": "布料太软：对照封样试盘带，检查卷带是否松塌",
    "sequin": "亮片脱落：按确认样复核亮片附着情况",
}


def seal_upload(request, data):
    """A private, immutable visual copy, never a workshop share or an original."""
    from .trade_workshop_images import _preview

    files = request.FILES
    if not files and "proof_keep" not in request.POST:
        return None
    if (set(files) != {"proof_photo"} or len(files.getlist("proof_photo")) != 1
            or request.POST.getlist("proof_keep") != ["on"] or data["decision"] != "确认封样"):
        raise ValidationError("仅确认封样时可留图。请核对款号和版次，选择一张图并确认留存。")
    try:
        photo = _preview(files["proof_photo"])
    except ValidationError:
        raise ValidationError("请使用不超过 2 MB、400 万像素、长边不超过 4096 的有效 JPG 或 PNG 静态封样图。") from None
    data["proof_photo_sha256"] = sha256(photo).hexdigest()
    return photo


def read_seal(request, order):
    from django.http import Http404, HttpResponse
    from django.shortcuts import get_object_or_404
    from .models import OrderAttachment

    query = request.GET
    key = query["seal_photo"]
    if (request.method != "GET" or set(query) != {"order", "tab", "seal_photo"}
            or any(len(v) != 1 for _, v in query.lists())
            or not key.isascii() or not key.isdecimal() or len(key) > 18):
        raise Http404
    record = get_object_or_404(OrderAttachment.objects.select_related("step"),
                               step_id=key, step__kind="proof", step__actor=request.user,
                               step__order=order, step__order__owner=request.user)
    details = record.step.details
    content = bytes(record.content)
    if (details.get("decision") != "确认封样" or not content
            or sha256(content).hexdigest() != details.get("proof_photo_sha256")):
        raise Http404
    return HttpResponse(content, content_type="image/jpeg", headers={
        "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; default-src 'none'", "Cross-Origin-Resource-Policy": "same-origin",
    })


def proof_points(row):
    """Keep the original primary key. Additional checks are scoped to this same proof."""
    d = row.details
    if d.get("checkpoint"):
        yield str(row.pk), d["checkpoint"]
    if d.get("proof_share") is True:
        for index, text in enumerate(d.get("extra_checkpoints", ()), 1):
            yield f"{row.pk}:{index}", text


def proof_source(sources, key, item, point):
    row = sources.get(key.split(":", 1)[0])
    if row and row.details["item"] == item and dict(proof_points(row)).get(key) == point:
        return row
    return None


def proof_status(groups, items):
    latest, checks = {}, defaultdict(dict)
    for row in groups["proof"]:
        d = row.details
        code = d["item"]
        latest[code] = row
        for key, point in proof_points(row):
            checks[code][point] = key
    pending = []
    for code, row in latest.items():
        d = row.details
        if d["design_id"] != items[code].pk or d["decision"] != "确认封样":
            pending.append(code)
        items[code].proof_checks = list(checks[code])
        items[code].proof_ids = list(checks[code].values())
    return latest, pending


def validate_proof(data, snapshot):
    groups = snapshot["groups"]
    if groups["stock"] or groups["plan"]:
        raise ValidationError("已经收料或排产，产前样已锁定，变更请另开修订单。")
    item = data["item"]
    history = [r.details for r in groups["proof"] if r.details["item"] == item]
    data["design_id"] = snapshot["items"][item].pk
    version = data["version"].casefold()
    matching = [d for d in history if d["version"].casefold() == version
                and d["design_id"] == data["design_id"]]
    for name in ("proof_sent", "proof_reply", "proof_feedback"):
        if data.get(name):
            if name != "proof_feedback":
                if data[name] > timezone.localdate():
                    raise ValidationError("实际寄样或回复日期不能在未来。")
                data[name] = data[name].isoformat()
        else:
            data.pop(name, None)
    sent = data.get("proof_sent") or next((d["proof_sent"] for d in reversed(matching) if d.get("proof_sent")), None)
    if data.get("proof_reply") and sent and data["proof_reply"] < sent:
        raise ValidationError("客户回复不能早于本款本版寄样日。")
    selected = data.pop("proof_findings", [])
    if selected:
        if not data.get("proof_share"):
            raise ValidationError("请先核对勾选内容并确认可以提供给采购、车间和质检。")
        if data["decision"] == "待客户确认":
            raise ValidationError("待确认时请只记寄样与反馈，待客户明确意见后再选整改项。")
        points = [text for key, text in PROOF_FINDINGS.items() if key in selected]
        if not data["checkpoint"]:
            data["checkpoint"] = points[0]
        data["extra_checkpoints"] = [text for text in points if text != data["checkpoint"]]
    else:
        data.pop("proof_share", None)
    # A repeated seal must not supersede a newer pending sample or invalidate review.
    if history and (data == history[-1] or (data["decision"] == "确认封样" and data in history)):
        raise ValidationError("这条产前样记录已保存，请核对当前版次。如有新回复，请更新依据。")
    if data["decision"] == "退回整改" and not (data["defect"] and data["checkpoint"]):
        raise ValidationError("退回时请填写发现的问题和采购、质检核对点。")
    if data["decision"] == "确认封样":
        if not data["location"] or not data["checkpoint"]:
            raise ValidationError("确认前请登记封样位置和采购、质检核对点。")
        if data["defect"]:
            raise ValidationError("有问题待处理时请选择退回整改，整改完成后填写复验结果。")
        rejected = {d["version"].casefold() for d in history if d["decision"] == "退回整改"}
        if data["version"].casefold() in rejected:
            raise ValidationError("这一版已退回，请填写复样的新编号。")
        if rejected and not data["correction"]:
            raise ValidationError("本款曾退回，请填写整改与复验结果后再封样。")
    # A late pending row must not revive a superseded seal, even with altered evidence.
    first = next((i for i, d in enumerate(history) if d["version"].casefold() == version), len(history))
    if any(d["version"].casefold() != version or d["design_id"] != data["design_id"]
           for d in history[first:]):
        raise ValidationError("旧版回复不能替代后续样版，请核对最新版本或另录复样。")


def parcel_key(details):
    return details["carrier"].casefold(), details["tracking"].casefold()


def _parcel_samples(groups, prior):
    # Repeated corrections append rows. Only accept samples from the original dispatch's
    # buyer interval, even if the order has since been reassigned more than once.
    start, end = 0, None
    dispatch = None
    if prior:
        key = parcel_key(prior.details)
        dispatch = next(r.pk for r in groups["parcel"] if parcel_key(r.details) == key)
    for change in buyer_changes((r.pk, r.details) for r in groups["lead"]):
        if dispatch is not None and change > dispatch:
            end = change
            break
        start = change
    historical = end is not None
    recorded = set(prior.details.get("swatches") or ()) if prior else set()
    if historical:
        samples = {str(r.pk): r for r in groups["sample"] if start < r.pk < end and str(r.pk) in recorded}
    else:
        samples = {str(r.pk): r for r in groups["sample"] if r.pk > start}
    if prior and (not recorded or not recorded.issubset(samples)):
        # A previous mixed or untraceable shipment cannot safely be reassigned.
        return {}, True
    return samples, historical


def parcel_form(snapshot, editing, data=None):
    from .trade_forms import step_form
    prior = next((r for r in snapshot["parcels"] if str(r.pk) == editing), None)
    samples, historical = _parcel_samples(snapshot["groups"], prior)
    choices = [(key, f'{row.details["item"]} · {row.details["sample_id"]}（记录 #{key}）')
               for key, row in reversed(samples.items())]
    form = step_form("parcel", {"swatches": choices}, data, initial=prior.details if prior else None)
    form.dispatch_id = prior.dispatch_id if prior else None
    form.historical_parcel = historical
    form.receipt_issue = prior is not None and prior.receipt_issue
    field = form.fields["swatches"]
    if historical:
        field.label = "客户关联已变更，请保留原运单的全部样品" if choices else "原运单与样品归属不一致，请核对历史记录"
    elif not choices:
        field.label = "请先为当前客户登记样品，再新增寄样记录"
    field.error_messages["invalid_choice"] = "该样品不适用于本次寄样，请核对客户和原运单。"
    return form


def validate_parcel(data, snapshot):
    today = timezone.localdate()
    sent, signed = data["sent"], data["signed"]
    if sent > today or signed and not sent <= signed <= today:
        raise ValidationError("寄出日不能晚于今天，签收日须在寄出日至今天之间。")
    if data["wait_days"] > 365:
        raise ValidationError("请将回访间隔设在 0 至 365 天内。")
    if data["outcome"] != "待回访" and not data["feedback"]:
        raise ValidationError("请填写反馈或处理依据。")
    if data["outcome"] == "已转单" and not snapshot["contract"]:
        raise ValidationError("先登记本单合同，再确认这次寄样已转单。")
    prior = next((r for r in snapshot["parcels"] if parcel_key(r.details) == parcel_key(data)), None)
    samples, historical = _parcel_samples(snapshot["groups"], prior)
    if not samples or not set(data["swatches"]).issubset(samples):
        raise ValidationError("该样品不适用于本次寄样，请核对客户和原运单。")
    if historical:
        if data["outcome"] == "已转单":
            raise ValidationError("这次寄样属于原客户，不能用当前客户的合同标记为已转单。")
        if sorted(data["swatches"]) != sorted(prior.details["swatches"]):
            raise ValidationError("客户关联已变更，请保留原运单的全部样品。")
        data["swatches"] = prior.details["swatches"]
    codes = {key: (row.details["item"], row.details["sample_id"]) for key, row in samples.items()}
    if len({codes[k] for k in data["swatches"]}) != len(data["swatches"]):
        raise ValidationError("同一样品请选择一个版次记录，避免重复。")
    data["contents"] = "、".join(" · ".join(codes[k]) for k in data["swatches"])
    data["channel"] = (prior.details if prior else snapshot["lead"]).get("channel", "未记录")
    if signed and data["outcome"] == "待回访":
        data["follow_up"] = signed + timedelta(days=data["wait_days"])


def _unverified_samples(details, current):
    """Legacy parcels could mix samples across buyers. Never infer a match from a sample name."""
    refs = details.get("swatches")
    return not isinstance(refs, list) or not refs or any(
        not isinstance(ref, str) or ref not in current for ref in refs)


def _receipt_issue(details, today):
    """Historical rows must meet the same receipt date bounds as a new parcel."""
    signed = details.get("signed")
    if signed is None or signed == "":
        return bool(details.get("follow_up"))
    try:
        return not date.fromisoformat(details.get("sent")) <= date.fromisoformat(signed) <= today
    except (TypeError, ValueError):
        return True


def _parcel_follow_up(details, receipt_issue):
    # A historical correction may carry a stale reminder even after the outcome changed.
    if receipt_issue or details.get("outcome") != "待回访" or not details.get("signed"):
        return None
    try:
        follow = date.fromisoformat(details.get("follow_up"))
        if follow >= date.fromisoformat(details["signed"]):
            return follow.isoformat()
    except (TypeError, ValueError):
        pass
    return None


def parcel_status(groups, lead, today):
    boundary = buyer_boundary(groups)
    original, latest = {}, {}
    for row in groups["parcel"]:
        key = parcel_key(row.details)
        original.setdefault(key, row.pk)
        latest[key] = row
    # Even before a buyer change, explicit sample IDs must belong to this order.
    current = {str(r.pk) for r in groups["sample"] if r.pk > boundary}
    notices = []
    contracted = bool(groups["contract"] and groups["contract"][-1].details)
    for key, row in latest.items():
        row.receipt_issue = _receipt_issue(row.details, today)
        row.conversion_issue = not contracted and row.details.get("outcome") == "已转单"
        row.dispatch_id = original[key]
        row.historical_parcel = row.dispatch_id < boundary
        row.unverified_samples = not row.historical_parcel and _unverified_samples(row.details, current)
        active = not row.historical_parcel and not row.unverified_samples
        row.follow_up = _parcel_follow_up(row.details, row.receipt_issue) if active else None
        if row.follow_up and row.follow_up <= today.isoformat() and lead.get("stage") not in ("暂停", "拒绝联系"):
            notices.append(f'寄样回访到期 · {row.details["tracking"]} · {row.details["contents"]}')
    return list(reversed(latest.values())), notices


def _parcel_rate(won, total):
    if not total:
        return None
    return (Decimal(won) * 100 / total).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def parcel_report(owner, today):
    """Only read this owner's relevant events when the report is opened."""
    from django.db.models import Case, When
    from .models import TradeStep
    ids = TradeStep.objects.filter(order__owner=owner, kind="parcel").values("order_id")
    # Only IDs are needed for samples, never sample fees or confidential notes.
    payload = Case(When(kind="sample", then=None), default="details")
    rows = (TradeStep.objects.filter(order_id__in=ids, kind__in=("parcel", "lead", "contract", "sample"))
            .order_by("order_id", "pk")
            .values_list("order_id", "order__number", "order__customer", "kind", payload, "pk"))
    totals = defaultdict(lambda: dict(sent=0, signed=0, won=0, signed_won=0,
                                      signed_pending=0, upcoming=0, due=0, postage=Decimal(0)))
    documents = dict(total=0, won=0, explicit_no=0, unknown=0)
    lines = []
    for order_id, events in groupby(rows.iterator(), key=lambda r: r[0]):
        latest, lead, contracted = {}, {}, False
        leads, original, samples = [], {}, set()
        for _, number, customer, kind, data, step_id in events:
            if kind == "lead":
                lead = data
                leads.append((step_id, data))
            elif kind == "contract":
                contracted = bool(data)  # Same latest contract as state() and validate_parcel().
            elif kind == "sample":
                samples.add(step_id)
            else:
                key = parcel_key(data)
                original.setdefault(key, (step_id, data.get("channel") or "未记录"))
                latest[key] = (step_id, data)
        boundary = max(buyer_changes(leads), default=0)
        current = {str(pk) for pk in samples if pk > boundary}
        outcomes = set()
        for key, (parcel_id, d) in latest.items():
            dispatch_id, channel = original[key]
            historical = dispatch_id < boundary
            unverified = not historical and _unverified_samples(d, current)
            active = not historical and not unverified
            receipt_issue = _receipt_issue(d, today)
            signed = bool(d.get("signed")) and not receipt_issue
            outcome = d.get("outcome")
            won = active and contracted and outcome == "已转单"
            # Preserve unresolved signed history before any buyer change, without making it actionable.
            pending = (active or not boundary) and signed and not won and outcome not in ("未转单", "已退回")
            stopped = not active or lead.get("stage") in ("暂停", "拒绝联系")
            follow = _parcel_follow_up(d, receipt_issue) if active else None
            due = bool(follow and not stopped and follow <= today.isoformat())
            if active and leads:
                if won:
                    outcomes.add("won")
                else:
                    outcomes.add("explicit_no" if outcome == "未转单" else "unknown")
            for key in (("全部", "全部寄样"), ("渠道", channel), ("客户", customer)):
                t = totals[key]
                t["sent"] += 1
                t["signed"] += int(signed)
                t["signed_won"] += int(signed and won)
                t["signed_pending"] += int(pending)
                t["won"] += int(won)
                t["upcoming"] += int(bool(follow and not stopped and not due))
                t["due"] += int(due)
                t["postage"] += Decimal(d["postage"])
            lines.append(dict(order_id=order_id, number=number, customer=customer, channel=channel,
                              dispatch_id=dispatch_id, parcel_id=parcel_id, parcel=d,
                              follow_up=follow, due=due, stopped=stopped,
                              historical=historical, unverified_samples=unverified, receipt_issue=receipt_issue,
                              conversion_issue=not contracted and outcome == "已转单"))
        # One inquiry document per order with a lead, regardless of packages or corrections.
        # A pending sibling cannot establish a negative outcome for the whole document.
        if outcomes:
            documents["total"] += 1
            if "won" in outcomes:
                documents["won"] += 1
            elif outcomes == {"explicit_no"}:
                documents["explicit_no"] += 1
            else:
                documents["unknown"] += 1
    for t in totals.values():
        t["rate"] = _parcel_rate(t["won"], t["sent"])
        t["signed_rate"] = _parcel_rate(t["signed_won"], t["signed"])
        t["unsigned"] = t["sent"] - t["signed"]
    lines.sort(key=lambda line: (not line["due"], line["follow_up"] or "9999", line["number"]))
    return dict(totals=sorted(totals.items()), lines=lines, documents=documents)


def cost(data):
    return sum(Decimal(str(data.get(k) or 0)) for k in ("plate", "film", "proof_fee"))


def validate_sample(data, qty, snapshot):
    total = cost(data)
    history = (row.details for row in reversed(snapshot["groups"]["sample"])
               if row.details["item"] == data["item"] and row.details["sample_id"] == data["sample_id"])
    old = next(history, {})
    current = Decimal(old.get("deducted") or "0")
    if current > (data["deducted"] or 0):
        if data["deducted"] is None or not data["evidence"] or data["evidence"] == old.get("evidence"):
            raise ValidationError("调低已抵金额须明确填写新累计金额（含 0）和新的更正凭据。")
    if data["edition"] == "沿用旧版" and not data["previous"]:
        raise ValidationError("请注明沿用的旧版编号或原单号。")
    if data["payer"] == "自担" and (data["minimum"] or data["deducted"]):
        raise ValidationError("自担费用不抵客户货款，请留空抵扣门槛和已抵金额。")
    if data["minimum"] and not total:
        raise ValidationError("没有版费或打样费，无需设置抵扣门槛。")
    if data["deducted"]:
        if not snapshot["contract"] or not data["minimum"] or qty < data["minimum"]:
            raise ValidationError("本单尚未签约或数量没有达到抵扣门槛。")
        if data["deducted"] > total:
            raise ValidationError("累计抵扣不能超过本次开发费。")
        if not data["evidence"]:
            raise ValidationError("请注明实际抵扣凭据。")
    # A copied historical form carries today's order revision, even for a superseded credit or reversal.
    if data["deducted"] is not None and data["deducted"] != current and data["evidence"] and any(
        prior.get("evidence") == data["evidence"] and prior.get("deducted") not in (None, "")
        and Decimal(prior["deducted"]) == data["deducted"] for prior in history
    ):
        raise ValidationError("这笔抵扣金额和凭据已被后续记录更正，请核对后填写新的凭据。")
    data["result"] = f'{data["sample_id"]} · {data["edition"]} · {data["payer"]} {total:f} 元'


def sample_summary(snapshot):
    latest = {}
    for row in snapshot["groups"]["sample"]:
        data = row.details
        latest[data["item"], data["sample_id"]] = data
    own = customer = available = applied = Decimal(0)
    lines = []
    for (item, code), d in latest.items():
        qty = int(snapshot["items"][item].details["qty"])
        total, credited = cost(d), Decimal(d["deducted"] or "0")
        threshold = d["minimum"]
        eligible = threshold and qty >= threshold
        if d["payer"] == "自担":
            own += total
        else:
            customer += total
        remaining = total - credited if eligible else Decimal(0)
        applied += credited
        available += remaining
        lines.append(dict(item=item, code=code, total=total, payer=d["payer"], qty=qty,
                          minimum=threshold, applied=credited, remaining=remaining,
                          review=credited and not eligible))
    return dict(lines=lines, own=own, customer=customer, available=available, applied=applied)
