"""Checks shared by the order form and production worksheet preview."""
from decimal import Decimal, localcontext, ROUND_CEILING
from django.core.exceptions import ValidationError


BARCODES = (("code", "单件条码"), ("carton_code", "外箱条码"))


def barcode(value):
    # Never cast to a number: a leading zero is a significant digit.
    return "".join(str(value or "").split())


def barcode_error(value, other=False):
    if not value:
        return ""
    if not (value.isascii() and value.isdecimal() and len(value) == 13):
        return "" if other else "请填写 13 位数字，其他格式请先核实客户要求"
    # GS1 modulo 10, alternating weights from the check digit to the left.
    if sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(reversed(value))) % 10:
        return "末位校验码不符，请核对原始标签"
    return ""


def validate_barcodes(data, items):
    taken = {}
    for key, row in items.items():
        if key != data["item"]:
            for field, label in BARCODES:
                taken[barcode(row.details.get(field))] = f"款号 {key} 的{label}"
    errors = {}
    for field, label in BARCODES:
        value = barcode(data.get(field))
        if not value:
            continue
        message = barcode_error(value, data.get("other_barcodes"))
        if message:
            errors[field] = f"{label}：{message}。"
            continue
        if value in taken:
            errors[field] = f"{label}与{taken[value]}重复，请核实。"
            continue
        taken[value] = f"本款的{label}"
        data[field] = value
    if errors:
        raise ValidationError(errors)


def carton_marks(design, pack):
    """One label pair per range, never allocating one object for every box."""
    full, tail = divmod(int(design["qty"]), int(design["per_box"]))
    first = int(pack["first"])
    rows = []
    for count, units, prefix in ((full, int(design["per_box"]), ""), (int(bool(tail)), tail, "tail_")):
        if not count:
            continue
        rows.append({
            "item": design["item"], "name": design["name"], "customer_part": design.get("customer_part", ""),
            "unit_code": design.get("code", ""), "carton_code": design.get("carton_code", ""),
            "first": first, "last": first + count - 1, "each": units, "tail": bool(prefix),
            "net": str(pack[prefix + "net"]), "gross": str(pack[prefix + "gross"]),
            "size": " × ".join(str(pack[k]) for k in ("length", "width", "height")),
        })
        first += count
    return rows


def allocate_freight(packs, quantities, total, basis):
    """Split whole cents by weight/volume, then distribute the remaining cents."""
    with localcontext() as ctx:
        ctx.prec = 64
        cents = int(total * 100)
        amounts = [Decimal(row[basis]) for row in packs]
        combined = sum(amounts)
        if combined <= 0 or any(x <= 0 for x in amounts):
            raise ValidationError("请先核对每款箱规和毛重。")
        shares = [divmod(cents * amount, combined) for amount in amounts]
        extra = cents - sum(int(q) for q, _ in shares)
        priority = sorted(range(len(packs)), key=lambda i: (-shares[i][1], packs[i]["item"]))
        round_up = set(priority[:extra])
        result = []
        for i, row in enumerate(packs):
            amount = (shares[i][0] + int(i in round_up)) / 100
            item = row["item"]
            per_piece = amount / quantities[item]
            # A cent spread over many pieces is still a non-zero reference price.
            reference = f"{per_piece:.6f}"
            if amount and reference == "0.000000":
                reference = f"{per_piece:.10f}"
            result.append(dict(item=item, qty=quantities[item], amount=f"{amount:.2f}",
                               per_piece=reference))
        return result


def _load_percent(ratio):
    rounded = f"{ratio*100:.2f}"
    if rounded == "0.00" and ratio > 0:
        return "不足 0.01"
    if rounded == "100.00" and ratio != 1:
        return "略高于 100.00" if ratio > 1 else "略低于 100.00"
    return rounded


def carton_range_issue(packs):
    """Apply the existing per-style number rule to saved rows before adding cartons."""
    if len(packs) < 2:
        return
    try:
        ranges = sorted((int(row.details["first"]), int(row.details["boxes"])) for row in packs.values())
    except (KeyError, TypeError, ValueError, OverflowError):
        return "箱号范围不完整，请核对各款的首箱号和箱数。"
    for (first, count), (start, _) in zip(ranges, ranges[1:]):
        if first + count > start:
            return f"不同款式的箱号在第 {start} 箱重叠，请核对各款的装箱记录。"


def carton_measurements(pack, count):
    """Keep readable sides. Only use volume when it reconciles with the saved carton total."""
    def positive(key):
        try:
            value = Decimal(str(pack.get(key)))
        except ArithmeticError:
            return None
        return value if value.is_finite() and value > 0 else None

    dims = [positive(k) for k in ("length", "width", "height")]
    if all(dims):
        with localcontext() as ctx:
            ctx.prec = 64
            volume = dims[0] * dims[1] * dims[2] / 1000000
            if volume * count == positive("cbm"):
                return dims, volume
    return dims, None


def packing_totals(packs):
    """Withhold the whole summary if any current style lacks usable carton totals."""
    if carton_range_issue(packs):
        return None
    totals = [Decimal(0)] * 4
    with localcontext() as ctx:
        ctx.prec = 64
        try:
            for row in packs.values():
                values = [Decimal(str(row.details[k])) for k in ("boxes", "cbm", "sum_net", "sum_gross")]
                if not all(n.is_finite() and n > 0 for n in values):
                    return None
                boxes, _, net, gross = values
                # A saved style needs dimensions even on older rows without printed marks.
                if any(k in row.details for k in ("item", "length", "width", "height", "mark_rows")):
                    if carton_measurements(row.details, boxes)[1] is None:
                        return None
                if boxes != boxes.to_integral_value() or net > gross:
                    return None
                totals = [a + b for a, b in zip(totals, values)]
        except (KeyError, TypeError, ValueError, ArithmeticError):
            return None
    return totals


def container_check(packs, spec):
    """Necessary bounds for intact upright cartons. No assumption of a feasible layout."""
    with localcontext() as ctx:
        ctx.prec = 64
        for pack in packs:
            for name in ("length", "width", "height", "cbm", "sum_gross"):
                if pack.get(name) in ("", None) or Decimal(pack[name]) <= 0:
                    raise ValidationError(f"{pack['item']} 缺少有效的箱规、总体积或毛重，请重新核对装箱清单。")
        volume = sum(Decimal(d["cbm"]) for d in packs)
        weight = sum(Decimal(d["sum_gross"]) for d in packs)
        volume_ratio = volume / spec["capacity"]
        weight_ratio = weight / spec["payload"]
        minimum = int(max(volume_ratio, weight_ratio).to_integral_value(rounding=ROUND_CEILING))
        warnings = []
        heavy = bulky = central = 0
        for pack in packs:
            item = pack["item"]
            boxes = int(pack.get("boxes") or 0)
            length, width, height = (Decimal(pack[k]) for k in ("length", "width", "height"))
            rotations = [(length, width), (width, length)]
            inside = rotations
            if spec.get("inside_length"):
                inside = [(a, b) for a, b in rotations if a <= spec["inside_length"]
                          and b <= spec["inside_width"] and height <= spec["inside_height"]]
                # Over half on every axis in every allowed orientation forces overlap
                # at the container centre. Ignore the door here, as turning may be possible.
                if inside and height * 2 > spec["inside_height"] and all(
                    a * 2 > spec["inside_length"] and b * 2 > spec["inside_width"] for a, b in inside
                ):
                    central += boxes
            if not inside:
                warnings.append(f"{item} 的箱规与柜内或柜门尺寸不符，直立水平转向后仍超出柜内尺寸。")
            elif spec.get("door_width"):
                passing = [(a, b) for a, b in rotations if b <= spec["door_width"] and height <= spec["door_height"]]
                if not passing:
                    warnings.append(f"{item} 的箱规与柜内或柜门尺寸不符，直立时门宽或门高不足。")
                elif not any(pair in passing for pair in inside):
                    warnings.append(f"{item} 进门方向与柜内摆放方向不同，请现场核对转向空间，不能按直进试算。")
            carton_volume = length * width * height / 1000000
            if carton_volume > spec["capacity"]:
                warnings.append(f"{item} 单箱体积已超过每柜可用体积。")
            if carton_volume * 2 > spec["capacity"]:
                bulky += boxes
            marks = pack.get("mark_rows") or []
            weights = []
            for row in marks:
                gross = Decimal(row["gross"])
                weights.append(gross)
                if gross * 2 > spec["payload"] and "last" in row and "first" in row:
                    heavy += int(row["last"]) - int(row["first"]) + 1
            if not weights and boxes == 1:
                weights = [Decimal(pack["sum_gross"])]
                heavy += int(weights[0] * 2 > spec["payload"])
            elif not weights:
                weights = [Decimal(pack["gross"]), Decimal(pack.get("tail_gross") or 0)]
            if max(weights) > spec["payload"]:
                warnings.append(f"{item} 单箱已超过每柜可用载重。")
        # Each bound is independent. The same carton can contribute to all three.
        bound, reason = max((heavy, "单箱毛重超过可用载重的一半"), (bulky, "单箱体积超过可用体积的一半"),
                            (central, "直立摆放时各边都超过柜内对应尺寸的一半"))
        if not warnings and bound > minimum:
            warnings.append(f"仅按总体积和毛重下限为 {minimum} 柜。其中 {bound} 箱{reason}，这些箱子不能同柜，"
                            f"至少需要 {bound} 柜。实际混装仍需核实。")
            minimum = bound
        return dict(minimum=minimum, warnings=warnings, volume_pct=_load_percent(volume_ratio),
                    weight_pct=_load_percent(weight_ratio), volume_over=volume_ratio>1, weight_over=weight_ratio>1,
                    dimensions=bool(spec.get("inside_length")), door=bool(spec.get("door_width")))
