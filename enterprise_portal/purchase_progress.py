"""Private supplier milestones. Never infer stock, physical dispatch or a signed receipt."""
from datetime import date

from django import forms
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render

from .deadlines import calendar_field


STAGES = (("sample", "打样"), ("production", "生产"), ("dispatch", "发货"))
KIND = "supplier_progress"


def purchase_groups(order):
    # Preserve the purchase page's representative line, including after a material revision.
    lines = order.steps.filter(kind="material").values_list("pk", "details").order_by("pk")
    latest = {d["material"]: (pk, d) for pk, d in lines}
    groups = {}
    for pk, d in latest.values():
        groups.setdefault((d["vendor"], d["purchase"]), []).append((pk, d))
    return groups


class ProgressForm(forms.Form):
    progress_note = forms.CharField(label="核对依据或本次跟进结果", max_length=400,
                                    widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, now, initial, data):
        super().__init__(initial=initial, data=data)
        self.now = now
        self.stages = []
        for key, label in STAGES:
            self.fields[key+"_due"] = calendar_field(label+"截止日", False)
            self.fields[key+"_done"] = calendar_field(label+"实际完成日", False)
            self.stages.append((label, self[key+"_due"], self[key+"_done"]))

    def clean(self):
        data = super().clean()
        for key, label in STAGES:
            done = data.get(key+"_done")
            if done and not data.get(key+"_due"):
                self.add_error(key+"_due", f"请补填{label}截止日。")
            if done and done > self.now:
                self.add_error(key+"_done", "实际完成日不能晚于今天。")
        for suffix, name in (("_due", "截止日"), ("_done", "实际完成日")):
            days = [data[k+suffix] for k, _ in STAGES if data.get(k+suffix)]
            if days != sorted(days):
                raise forms.ValidationError(f"{name}应按打样、生产、发货的先后顺序填写。")
        if not self.errors and not any(data[k+"_due"] for k, _ in STAGES):
            raise forms.ValidationError("请至少填写一个已核实的截止日。")
        cleared = [self.fields[field].label for field in self.fields
                   if field != "progress_note" and self.initial.get(field) and not data.get(field)]
        if cleared and not self.errors and self.data.get("confirm_clear") != "on":
            raise forms.ValidationError("请核对并勾选确认清空以下日期：" + "、".join(cleared))
        return data


def _describe(key, lines, prior, now):
    ids = [pk for pk, _ in lines]
    stale = bool(prior and prior["lines"] != ids)
    current = prior if prior and not stale else {}
    earliest = min((d["arrival"] for _, d in lines if d.get("arrival")), default=None)
    statuses, warnings = [], []
    finished = True
    for prefix, label in STAGES:
        due, done = current.get(prefix+"_due"), current.get(prefix+"_done")
        level, text = "future", "未登记"
        if due and done:
            level, text = "done", "逾期完成" if done > due else "已完成"
        elif due:
            finished = False
            gap = (date.fromisoformat(due) - now).days
            level = "late" if gap < 0 else "soon" if gap <= 1 else "future"
            text = f"逾期 {-gap} 天" if gap < 0 else "今天到期" if not gap else f"还剩 {gap} 天"
            if gap <= 1:
                warnings.append(label + text)
            if earliest and due > earliest:
                warnings.append(label+"截止日晚于最早计划到货日 "+earliest)
        statuses.append((label, level, text, due, done))
    if stale:
        warnings.append("物料已变更，请重新核对本单进度。")
    return dict(vendor=key[0], purchase=key[1], line=ids[-1], ids=ids, lines=[d for _, d in lines],
                stages=statuses, warnings=warnings, current=current, stale=stale, finished=bool(current and finished))


def _arrival_notes(order, cards):
    """Read one order snapshot. A completed supplier stage is not a stock movement."""
    from decimal import DecimalException
    from django.core.exceptions import ValidationError
    from .trade_logic import state
    from .trade_readiness import receipt_conflicts

    if not cards:
        return
    try:
        snapshot = state(order)
        materials = snapshot["materials"]
        disputed = {issue["material"] for issue in receipt_conflicts(snapshot)}
        held = {lot["material"] for lot in snapshot["inspection_lots"].values()
                if lot["inspection"] == "待复检"}
    except (KeyError, TypeError, ValueError, DecimalException, ValidationError):
        # Incomplete historical orders must still allow review of the original dates.
        materials = {}
    for card in cards:
        notes = card["arrivals"] = []
        for pk, line in zip(card["ids"], card["lines"]):
            code = line["material"]
            row = materials.get(code)
            title = f'{line.get("item", "")} · {code}　计划到货 {line.get("arrival") or "待核对"}'
            unit = line.get("unit")
            if not row or row.pk != pk or not unit or not row.received.is_finite() or row.received < 0:
                notes.append(title + " · 到货数量待核对")
                continue
            if code in disputed:
                notes.append(title + " · 同批合格数量不一致，请核对验收记录")
                continue
            # A transfer from another order can cover production without a supplier receipt.
            gap = getattr(row, "replenish", None)
            missing = gap["total"] if gap else (row.required_text if not row.received else "0")
            note = (f"{title} · 应到 {row.required_text} {unit} · 计费 {row.billable_text} {unit}"
                    f" · 合格到货 {row.received.normalize():f} {unit} · 到货缺口 {missing} {unit}")
            if gap and gap["free"]:
                note += f' · 计费部分还差 {gap["paid"]} {unit}，免费备品还差 {gap["free"]} {unit}'
            if code in held:
                note += " · 有批次待复检，未入库"
            if row.carried:
                note += " · 转入余料不计入供应商到货"
            if not snapshot["approved"]:
                note += " · 生产指令待核对"
            notes.append(note)


def overview(order, now):
    rows = order.steps.filter(kind=KIND).order_by("pk").values_list("details", flat=True)
    latest = {(d["vendor"], d["purchase"]): d for d in rows}
    if not latest:
        return []
    cards = [_describe(key, lines, latest[key], now) for key, lines in purchase_groups(order).items() if key in latest]
    _arrival_notes(order, cards)
    return sorted(cards, key=lambda row: not row["warnings"])


def editor(request, ctx, entry):
    """Writes arrive through the order/line path under the board's transaction and order lock."""
    order = ctx["order"]
    key = entry.vendor, entry.purchase
    lines = purchase_groups(order).get(key)
    if not lines:
        ctx["progress_retired"] = True
        return
    prior = order.steps.filter(kind=KIND, details__vendor=key[0], details__purchase=key[1]).order_by("-pk").first()
    now = ctx["now"]
    card = ctx["progress"] = _describe(key, lines, prior.details if prior else None, now)
    post = request.POST if request.method == "POST" else None
    form = ctx["progress_form"] = ProgressForm(now, card["current"], post)
    if post is None:
        _arrival_notes(order, [card])
        return
    required = {"action", "order_revision", "progress_line", *form.fields}
    if (request.FILES or set(post) - {"csrfmiddlewaretoken", "confirm_clear"} != required
            or any(len(values) != 1 for _, values in post.lists())):
        return HttpResponseBadRequest("请从采购单提交完整且唯一的进度记录。")
    if post["progress_line"] != str(card["line"]) or post["order_revision"] != str(order.revision):
        return render(request, "enterprise_portal/deadlines.html", {"conflict": True, "order": order}, status=409)
    if not form.is_valid():
        return render(request, "enterprise_portal/deadlines.html", ctx, status=400)
    details = {k: v.isoformat() if isinstance(v, date) else v for k, v in form.cleaned_data.items()}
    details.update(vendor=key[0], purchase=key[1], lines=card["ids"])
    if details == card["current"]:
        form.add_error(None, "这份进度已保存。")
        return render(request, "enterprise_portal/deadlines.html", ctx, status=409)
    order.steps.create(actor=request.user, kind=KIND, details=details)
    order.revision += 1
    order.save(update_fields=["revision", "updated"])
    target = f"contract={entry.pk}" if ctx["existing"] else f'order={order.pk}&line={card["line"]}'
    return redirect(f"{request.path}?{target}#supplier-progress")
