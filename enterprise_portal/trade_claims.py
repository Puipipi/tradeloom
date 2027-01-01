"""Quality disputes refer to one receipt. A claim never moves stock or money."""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.utils import timezone
from .trade_inspection import accepted_quantity, inspection_lots
from .trade_report_materials import attributed


def _first_receipts(stock):
    """Reuse the first receipt for each inspected lot, including after reinspection."""
    seen = set()
    for row in stock:
        d = row.details
        if d["movement"] != "到货验收":
            continue
        key = d["material"], (d.get("lot") or "").casefold()
        if key[1] and key in seen:
            continue
        seen.add(key)
        yield row


def _possible_receipts(groups):
    """Rule out contradictions without assigning pooled issues to lots or cartons."""
    shipped = next((r.details.get("day") for r in groups["ship"] if r.details.get("stage") == "已出运"), None)
    net, at_dispatch = defaultdict(Decimal), defaultdict(Decimal)
    latest, inspected, candidates = {}, {}, {}
    for row in reversed(groups["stock"]):
        d = row.details
        material, day = d["material"], d.get("day")
        if d["movement"] in ("生产领料", "余料退库"):
            issue = d["movement"] == "生产领料"
            amount = Decimal(d["amount"]) * (1 if issue else -1)
            net[material] += amount
            if day and (not shipped or day <= shipped):
                at_dispatch[material] += amount
                if issue:
                    latest[material] = max(latest.get(material, ""), day)
        elif d["movement"] == "到货验收":
            # Links use the first receipt. Confirmed usage refers to the passing inspection.
            ref = str(row.pk)
            admitted = ref if day and latest.get(material, "") >= day else None
            if d.get("lot"):
                admitted = inspected.setdefault((material, d["lot"].casefold()), admitted)
            if admitted:
                candidates[ref] = material, admitted

    allocated, used = defaultdict(Decimal), set()
    for report, part in attributed(groups.get("report", ())):
        if shipped and report.details["day"] > shipped:
            continue
        ref, material = part["receipt"], part["material"]
        amount = Decimal(part["used"])
        if amount > 0 and candidates.get(ref) == (material, ref):
            allocated[material] += amount
            used.add(ref)
    possible = set()
    for ref, (material, admitted) in candidates.items():
        # Later issues cannot expand the shipment pool. Returns can still reduce it.
        limit = min(net[material], at_dispatch[material])
        if limit > 0 and (allocated[material] < limit or admitted in used):
            possible.add(ref)
    return possible


def receipts(snapshot):
    found = {}
    for row in _first_receipts(snapshot["groups"]["stock"]):
        d = row.details
        mat = snapshot["materials"][d["material"]].details
        label = f'{mat["vendor"]} · {mat["purchase"]} · {d["material"]} · {d.get("lot") or "未填批号"} · {d["day"]} #{row.pk}'
        found[str(row.pk)] = (d, mat, label)
    return found


def _same_receipt(d, ref, source, mat):
    return (mat and d.get("receipt") == ref and d.get("material") == source["material"]
            and d.get("lot") == (source.get("lot") or "")
            and all(mat.get(k) and d.get(k) == mat[k] for k in ("vendor", "purchase", "item")))


def conflicting_claims(snapshot):
    """Keep a contradictory latest record in history without reviving an earlier result."""
    sources = receipts(snapshot)
    return {ref for ref, row in snapshot["claims"].items()
            if ref not in sources or not _same_receipt(row.details, ref, *sources[ref][:2])}


def active_links(groups, pack):
    live = {}
    for row in groups["lot_link"]:
        d = row.details
        if d["pack"] != pack:
            continue
        if d["cancel"]:
            live.pop(d["cancel"], None)
        else:
            live[str(row.pk)] = row
    return live


def _known_range(row, pack):
    start, end = row.details.get("box"), row.details.get("through")
    return (type(start) is int and type(end) is int
            and int(pack.details["first"]) <= start <= end <= int(pack.details["end"]))


def _documented(link, code):
    return (link.get("item") == code and isinstance(link.get("receipt"), str)
            and isinstance(link.get("evidence"), str) and bool(link["evidence"].strip()))


def _box_complaints(snapshot, box, code, pack, links, incoming):
    """Compare saved evidence with live links. A receipt remedy may have another cause."""
    receipts_by_id = {r["ref"]: r for r in incoming if r["eligible"]}
    live = {r.pk: receipts_by_id[r.details["receipt"]] for r in links
            if r.details["item"] == code and r.details["receipt"] in receipts_by_id}
    cases = []
    for row in snapshot["complaints"].values():
        d = row.details
        if (d.get("box"), d.get("item"), d.get("pack")) != (box, code, pack):
            continue
        ids = d.get("link_ids")
        saved = {n for n in ids if type(n) is int} if isinstance(ids, list) else set()
        cases.append(dict(case=row, changed=saved != live.keys(),
                          sources=[(key, entry) for key, entry in live.items() if key in saved]))
    return cases


def _confirmed_box(packs, raw):
    value = str(raw).strip()
    if not value.isascii() or not value.isdecimal() or not 1 <= len(value) <= 9 or not int(value):
        raise ValidationError("请输入一个正整数箱号。")
    box = int(value)
    matches = [(code, row) for code, row in packs.items()
               if int(row.details["first"]) <= box <= int(row.details["end"])]
    if len(matches) != 1:
        raise ValidationError("本单最新装箱记录中没有唯一匹配的箱号，请核对订单和箱号。")
    code, pack = matches[0]
    marks = [m for m in pack.details.get("mark_rows", []) if m["first"] <= box <= m["last"]]
    if not pack.details.get("confirmed_marks") or len(marks) != 1:
        raise ValidationError("缺少已确认的箱唛明细，请按原装箱单核对。")
    return box, code, pack, marks[0]


def trace_box(snapshot, raw):
    """Trace the packed style, not a guessed allocation of receipt lots."""
    box, code, pack, mark = _confirmed_box(snapshot["packs"], raw)
    groups = snapshot["groups"]
    possible = _possible_receipts(groups)
    history = []
    for ref, (source, mat, label) in receipts(snapshot).items():
        if mat["item"] != code:
            continue
        lot = source.get("lot")
        last = snapshot["inspection_lots"][source["material"], lot.casefold()] if lot else source
        if last.get("inspection") == "已退回" or accepted_quantity(last) <= 0:
            continue
        eligible = ref in possible and snapshot["materials"][source["material"]].issued > 0
        claim = snapshot["claims"].get(ref)
        conflict = claim is not None and not _same_receipt(claim.details, ref, source, mat)
        history.append(dict(ref=ref, label=label, received=accepted_quantity(last), unit=mat["unit"], eligible=eligible,
                            claim=None if conflict else claim, conflict=conflict, material=source["material"]))
    plans = {key: p for key, p in snapshot["plans"].items() if p.details["item"] == code}
    # Keep incomplete ranges in the audit trail. Never guess which cartons they cover.
    links, incomplete, at_start = [], [], []
    for row in active_links(groups, pack.pk).values():
        d = row.details
        if not _known_range(row, pack):
            incomplete.append(row)
            if d.get("item") == code and type(d.get("box")) is int and d["box"] == box:
                at_start.append(row)
        elif d["box"] <= box <= d["through"]:
            links.append(row)
    eligible_refs = {r["ref"] for r in history if r["eligible"]}
    unverified = {r.pk for r in links if not _documented(r.details, code) or r.details["receipt"] not in eligible_refs}
    return dict(box=box, item=code, pack=pack.pk, mark=mark, incoming=history, links=links,
                unverified=unverified, incomplete=incomplete, at_start=at_start,
                cases=_box_complaints(snapshot, box, code, pack.pk, [r for r in links if r.pk not in unverified], history),
                link_history=[r for r in groups["lot_link"] if r.details["item"] == code],
                transfers=[r.details for r in groups["stock"] if r.details["movement"] == "余料转入"
                           and snapshot["materials"][r.details["material"]].details["item"] == code],
                plans=list(plans.values()), reports=[r for r in groups["report"] if str(r.details["plan"]) in plans],
                quality=[r for r in groups["quality"] if r.details["item"] == code])


def _review_boxes(groups):
    """Index only single-source cases whose saved evidence still identifies the live link."""
    packs = {r.details.get("item"): r for r in groups["pack"]}
    cases = {r.details["case_no"].casefold(): r.details for r in groups["complaint"]
             if isinstance(r.details.get("case_no"), str) and r.details["case_no"].strip()}
    by_pack, boxes = {}, defaultdict(set)
    for case in cases.values():
        if type(case.get("box")) is not int or case.get("status") not in ("待核实", "处理中", "等客户确认"):
            continue
        try:
            box, code, pack, _ = _confirmed_box(packs, case.get("box"))
        except (ValidationError, KeyError, TypeError, ValueError):
            continue
        if case.get("pack") != pack.pk or case.get("item") != code:
            continue
        if pack.pk not in by_pack:
            # An incomplete range might cover this carton. Do not discard it and
            # present the remaining lot as the unique match.
            try:
                active = active_links(groups, pack.pk).values()
            except (KeyError, TypeError):
                continue
            if any(not _known_range(r, pack) for r in active):
                active = ()
            by_pack[pack.pk] = active
        links = [r for r in by_pack[pack.pk] if r.details["box"] <= box <= r.details["through"]]
        if len(links) != 1 or case.get("link_ids") != [links[0].pk]:
            continue
        link = links[0].details
        if _documented(link, code):
            boxes[code, link["receipt"]].add(box)
    return boxes


def supplier_followups(rows, today):
    """One review per open receipt claim. A shared batch is never proof of liability."""
    if not any(r.kind == "claim" for r in rows):
        return
    groups = defaultdict(list)
    for row in rows:
        groups[row.kind].append(row)
    claims = {str(r.details.get("receipt")): r for r in groups["claim"]}
    claims = {key: r for key, r in claims.items() if r.details.get("status") in ("待整改", "待复验", "待追偿")}
    if not claims:
        return
    materials = {r.details["material"]: r.details for r in groups["material"]}
    boxes = _review_boxes(groups)
    lots = inspection_lots(groups["stock"])
    possible = _possible_receipts(groups)
    for receipt in _first_receipts(groups["stock"]):
        ref, source = str(receipt.pk), receipt.details
        claim = claims.get(ref)
        if not claim or source["day"] > today:
            continue
        d, material = claim.details, source["material"]
        mat, lot = materials.get(material), source.get("lot") or ""
        if not _same_receipt(d, ref, source, mat):
            continue
        last = lots.get((material, lot.casefold()))
        eligible = last and accepted_quantity(last) > 0 and ref in possible
        yield mat["vendor"], dict(order=receipt.order_id, number=receipt.order.number, receipt=ref,
                                  lot=lot, status=d["status"], deadline=d.get("deadline") if isinstance(d.get("deadline"), str) else "",
                                  boxes=sorted(boxes[mat["item"], ref]) if eligible else [])


def validate_link(data, snapshot):
    trace = trace_box(snapshot, data["box"])
    active = active_links(snapshot["groups"], trace["pack"])
    if data["cancel"]:
        prior = active.get(data["cancel"])
        if not prior or (prior not in trace["links"] and prior not in trace["at_start"]):
            raise ValidationError("这条关联已撤回或不属于本箱。")
        source = prior.details
        data.update({k: source.get(k) for k in ("receipt", "label", "box", "through")})
    else:
        candidate = next((d for d in trace["incoming"] if d["ref"] == data["receipt"]), None)
        if not candidate or not candidate["eligible"]:
            raise ValidationError("请选择同款已合格入库且有对应领料记录的收货批次。请核对验收、退库和日报用料归属。")
        pack = snapshot["packs"][trace["item"]].details
        if not data["through"] or not data["box"] <= data["through"] <= int(pack["end"]):
            raise ValidationError("请核对末箱号，不能小于当前箱号或跨款。")
        if any(r.details.get("receipt") == data["receipt"] for r in trace["incomplete"]):
            raise ValidationError("该批次已有箱号范围不完整的关联，请先核对原记录，不能重复登记。")
        if any(r.details.get("receipt") == data["receipt"] and r.details["through"] >= data["box"]
               and r.details["box"] <= data["through"] for r in active.values()):
            raise ValidationError("该收货记录已关联其中部分箱号，请核对范围，或先撤回原记录。")
        data["label"] = candidate["label"]
    data.update(pack=trace["pack"], item=trace["item"])


def complaints(groups, today):
    current = {r.details["case_no"].casefold(): r for r in groups["complaint"]}
    alerts = []
    for row in current.values():
        d = row.details
        if d["status"] != "已结案" and d["follow_up"] <= today.isoformat():
            alerts.append(f'客诉 {d["case_no"]} · 第 {d["box"]} 箱待跟进，请到装箱清单处理。')
    return current, alerts


def validate_complaint(data, snapshot, currency):
    sent = next((r.details.get("day") for r in snapshot["groups"]["ship"] if r.details["stage"] == "已出运"), None)
    if not sent or not sent <= data["reported"].isoformat() <= timezone.localdate().isoformat():
        raise ValidationError("请先登记出运，反馈日期须在实际出运日至今天之间。")
    trace = trace_box(snapshot, data["box"])
    prior = snapshot["complaints"].get(data["case_no"].casefold())
    if data.pop("prior") != (str(prior.pk) if prior else "") or prior and prior.details["box"] != data["box"]:
        raise ValidationError("该客诉编号或箱号已变，请从原客诉点更新。")
    if prior and prior.details["status"] == "已结案" and not data["change"]:
        raise ValidationError("更正已结案客诉请填写原因。")
    if not 0 <= data["replacement"] <= data["affected"] <= trace["mark"]["each"]:
        raise ValidationError("补货件数不能超过受影响件数，受影响件数不能超过本箱实装量。")
    if data["credit"] != data["credit"].quantize(Decimal("0.01")):
        raise ValidationError("折让金额最多两位小数。")
    if data["status"] == "已结案":
        if not data["outcome"]:
            raise ValidationError("结案请填写客户认可的结果或凭据。")
        data["follow_up"] = None
    elif not data["follow_up"] or data["follow_up"] < data["reported"]:
        raise ValidationError("请填写跟进日期，且不要早于客户反馈日。")
    data.update(item=trace["item"], pack=trace["pack"], currency=currency,
                link_ids=[r.pk for r in trace["links"] if r.pk not in trace["unverified"]])


def claim_status(groups, today):
    records, alerts = {}, []
    for row in groups["claim"]:
        records[row.details["receipt"]] = row
    for row in records.values():
        d = row.details
        if d["status"] != "已结案" and d["deadline"] <= today.isoformat():
            alerts.append(f'{d["vendor"]} · {d["material"]} · {d["lot"] or "#"+d["receipt"]} '
                          f'{d["status"]}已到期，请在收货与领料核对。')
    return records, alerts


def validate_claim(data, snapshot):
    ref = data["receipt"]
    source, mat, label = receipts(snapshot)[ref]
    prior = snapshot["claims"].get(ref)
    if data.pop("prior") != (str(prior.pk) if prior else ""):
        raise ValidationError("这次收货的追偿记录已变化，请从原记录点更新。")
    if prior and prior.details["status"] == "已结案" and not data["change_note"]:
        raise ValidationError("结案后更正或重开请填写原因。")
    if data["deadline"].isoformat() < source["day"]:
        raise ValidationError("处理期限不能早于这次收货。")
    for key in ("expected", "repaid", "offset"):
        if data[key] != data[key].quantize(Decimal("0.01")):
            raise ValidationError("金额请填写到分。")
    left = data["expected"] - data["repaid"] - data["offset"]
    if left < 0:
        raise ValidationError("累计实收和抵扣不能超过本次要求的金额，请核对是否重复。")
    if (data["repaid"] or data["offset"]) and not data["payment_proof"]:
        raise ValidationError("请登记到账或抵扣凭据。")
    if prior and any(data[k] < Decimal(prior.details[k]) for k in ("expected", "repaid", "offset")) and not data["change_note"]:
        raise ValidationError("下调原金额时请填写更正原因。")
    lot = source.get("lot") or ""
    if data["status"] == "已结案":
        if not data["result_note"] or (left and not data["change_note"]):
            raise ValidationError("结案请注明复验或处理结果，未全额追回还需注明差额处理依据。")
        if lot and snapshot["inspection_lots"][source["material"], lot.casefold()]["inspection"] == "待复检":
            raise ValidationError("该批仍待复检，请先到收货与领料登记实际复验或整批退回。")
    data.update(vendor=mat["vendor"], purchase=mat["purchase"], item=mat["item"],
                material=source["material"], lot=lot, label=label, outstanding=left,
                late_days=max(0, (date.fromisoformat(source["day"]) -
                                  date.fromisoformat(mat["arrival"])).days))
