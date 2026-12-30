"""Local preview of workshop entries. A preview never writes a production record."""
from collections import defaultdict
from datetime import date, timedelta
import re
from unicodedata import normalize


AMOUNT = r"([0-9]{1,9}(?:\.[0-9]{1,6})?)"
ONES = r"[一二三四五六七八九]"
COUNT = (rf"([0-9]{{1,8}}|[零〇两]|{ONES}|{ONES}?十{ONES}?|"
         rf"[一二两三四五六七八九]百(?:[零〇]{ONES}|{ONES}十{ONES}?)?)")
GOOD = r"(?:合格品|合格|良品)(?:件数|数|了)?"
BAD = r"(?:不合格品|不合格|不良品|不良|次品|坏了|坏件)(?:件数|数)?"
USED = r"(?:实际投入用料|投入用料|投入|用料|耗料|用了|用掉了|耗用)"
WASTE = r"(?:报废耗料|报废|损耗)"
PERSON = r"(?:记录人|报工人|班组)"
ADJUSTMENT = (rf"改为|改成|更正|修正|作废|(?:扣[减除]?|减去?|[-−])\s*(?:{AMOUNT}|{COUNT})"
              r"\s*(?:件|个|人时|小时|米|码|卷|公斤|千克|克)")
LINE_REF = rf"上(?:一)?[行条]|第\s*{COUNT}\s*([行条])"
# Only standalone withdrawals refer to a report. "第1条取消加班" is unrelated.
VOID_REFS = rf"(?:{LINE_REF})(?:\s*[,、和及与]\s*(?:{LINE_REF}))*"
LINE_VOID = re.compile(
    rf"(?:请?(?:撤回|撤销|取消)\s*{VOID_REFS}|"
    rf"{VOID_REFS}[\s:,]*(?:请|已)?(?:撤回|撤销|取消|重复报工|重复录入))[。.!]?"
)
# Alternatives and corrections require one explicit operator before prefill.
UNRESOLVED_OPERATOR = re.compile(
    r"^[-—_.]+$|(?:^|\()(?:未知|不详|暂无|未定|待定|不确定|TBD|UNKNOWN)(?:班?$|\))"
    r"|[?→]|->|.或.|(?:待|未)(?:确认|核实|核对|指定|分配|确定)"
    r"|(?:早晚|早夜|白夜|早中晚|甲乙丙?)(?:两|二|三|[23])?班|^[\u4e00-\u9fff]{2,3}改[\u4e00-\u9fff]{2,3}$"
    rf"|{ADJUSTMENT}",
    re.IGNORECASE,
)
RULES = (
    ("item", r"款号:?(.{1,80})"), ("item", r"(.{1,80})款"),
    ("process", r"工序:?(.{1,100})"),
    ("station", r"工位:?(.{1,100})"),
    ("operator", PERSON+r":?(.{1,80})"),
    ("operator", r"(.{1,40}班)"),
    ("hours", r"(?:投入|共计|合计|总工时:?)?"+AMOUNT+r"人时"),
    ("hours", r"(?:总工时|总人时):?"+AMOUNT+r"(?:小时|人时)?"),
    ("good", GOOD+r":?"+COUNT+r"(?:件|个)?"),
    ("bad", BAD+r":?"+COUNT+r"(?:件|个)?"),
    ("used", USED+r":?"+AMOUNT+r"([^\d.\s]{0,5})"),
    ("waste", WASTE+r":?"+AMOUNT+r"([^\d.\s]{0,5})"),
)
DAYS = {"今天": 0, "今日": 0, "昨天": 1, "昨日": 1, "前天": 2}
DATES = r"([0-9]{4})([-/])([0-9]{1,2})\2([0-9]{1,2})"
NUMERIC_LABEL = rf"(?:{GOOD}|{BAD}|{USED}|{WASTE}|总人时|总工时|共计|合计)"
IDENTITY = ("item", "process", "station", "operator", "day")
MEASURES = ("hours", "good", "bad", "used", "waste")
LABELS = {"day":"日期","operator":"记录人或班组","hours":"总人时","good":"合格件数","bad":"不良件数",
          "used":"投入量","waste":"报废量"}


def _count(raw):
    if raw.isascii():
        return raw
    digits = dict(zip("零一二三四五六七八九", range(10)), 两=2, 〇=0)
    hundred, sep, rest = raw.partition("百")
    base = digits[hundred] * 100 if sep else 0
    rest = rest.lstrip("零〇") if sep else raw
    tens, sep, ones = rest.partition("十")
    if sep:
        return str(base + 10 * digits.get(tens, 1) + digits.get(ones, 0))
    return str(base + digits.get(rest, 0))


def _phrases(text, processes):
    # Preserve a comma between digits: a thousands separator must not truncate a number.
    text = normalize("NFKC", text)
    # Dictation may insert a pause directly between a label and its number.
    text = re.sub(rf"(^|[\s,、])({NUMERIC_LABEL}):?[,\r\n]\s*(?=[0-9零〇一二两三四五六七八九十])",
                  r"\1\2:", text)
    for raw in re.split(r"[\r\n\u2028\u2029。;、]|(?<![0-9]),|,(?![0-9])", text):
        phrase = raw.strip()
        if not phrase:
            continue
        if phrase in processes:
            yield phrase
            continue
        # Join only label/value and number/unit boundaries. Leave separated digits separate.
        phrase = re.sub(r"\s*:\s*", ":", phrase)
        phrase = re.sub(rf"({NUMERIC_LABEL}|{PERSON}|款号|工位|工序)\s+", r"\1", phrase)
        phrase = re.sub(r"(?<=[0-9零〇一二两三四五六七八九十])\s+(?=人时|小时|件|个|码|米|公斤|克|卷|千克)", "", phrase)
        phrase = re.sub(rf"(?<=件|个|码|米|克|卷)(?={NUMERIC_LABEL})", " ", phrase)
        yield from phrase.split()


def _read(phrase, today, processes):
    if phrase in DAYS:
        return "day", today - timedelta(days=DAYS[phrase])
    stamp = re.sub(r"^([0-9]{4})年([0-9]{1,2})月([0-9]{1,2})日$", r"\1-\2-\3", phrase)
    if match := re.fullmatch(DATES, stamp):
        try:
            day = date(int(match[1]), int(match[3]), int(match[4]))
        except ValueError:
            return "invalid_day", phrase
        return ("day", day) if date(2000, 1, 1) <= day <= today else ("invalid_day", phrase)
    if phrase in processes:
        return "process", phrase
    for key, pattern in RULES:
        if not (matched := re.fullmatch(pattern, phrase)):
            continue
        value = matched[1]
        if key == "operator" and (
            re.search(rf"[:/&+和与及]|{PERSON}|{NUMERIC_LABEL}|今天|昨天|今日|昨日|前天|款号|工序|工位|人时|班.+班", value)
            or UNRESOLVED_OPERATOR.search(value)
            or any(p and p in value for p in processes)
        ):
            return "unknown", phrase
        if key in ("good", "bad"):
            value = _count(value)
        if key in ("used", "waste"):
            value = (value, matched[2])
        return key, value
    if re.fullmatch(r"(?:做了|完成了?|一共做了|总共)[0-9零〇一二两三四五六七八九十百千万]+(?:件|个)?", phrase):
        return "total", phrase
    return "unknown", phrase


def preview_text(text, snapshot, today):
    # NFKC folds superscripts and circled annotations into ordinary digits (20² -> 202).
    if any(not c.isdecimal() and normalize("NFKC", c).isdecimal() for c in text):
        return dict.fromkeys(("plan", "day", "operator", "hours", "good", "bad"), ""), [
            "数字含上标或圈号等符号，请核对原文，用普通数字或全角数字重写。"
        ]
    values = defaultdict(list)
    processes = {r.details["process"] for r in snapshot["plans"].values()}
    late_identity = False
    for phrase in _phrases(text, processes):
        key, value = _read(phrase, today, processes)
        # A second record can start halfway through a paste with no repeated field.
        if key in IDENTITY and any(k in values for k in (*MEASURES, "total")):
            late_identity = True
        values[key].append(value)

    warnings = []
    unknown = values.get("unknown", []) + values.get("invalid_day", [])
    if unknown:
        warnings.append("未带入，请核对原句：" + "、".join(unknown))
    if "total" in values:
        warnings.append("做完的总数不等于合格件数，请单独填写合格件数。")
    labels = {**LABELS, "item": "款号", "station": "工位", "process": "工序", "total": "完成总数"}
    repeated = [labels[k] for k, v in values.items() if len(v) > 1 and k in labels]
    if repeated:
        warnings.append("同一项出现多次：" + "、".join(repeated) + "。")
    single = {k:v[0] for k,v in values.items() if len(v) == 1}
    candidates = [key for key, plan in snapshot["plans"].items() if all(
        field not in values or plan.details[field] == single.get(field) for field in ("item", "process", "station")
    )]
    unmatched = not candidates and any(k in values for k in ("item", "process", "station"))
    # Never combine measures across uncertain boundaries, even for different field names.
    if repeated or late_identity or unknown or unmatched or ("total" in values and "good" in values):
        warnings.append("无法确认是一条报工，已暂停预填人员、工序与数量。请先写日期、班组、款号和工序，再写数量。多条请分开粘贴。")
        single = {"day": single.get("day", "") if "invalid_day" not in values else ""}
    initial = {k:single.get(k, "") for k in ("day", "operator", "hours", "good", "bad")}
    for key in ("used", "waste"):
        if key in single and not single[key][1]:
            warnings.append(LABELS[key] + "缺少单位，请按领料单位补全。")
            del single[key]
    if len(candidates) == 1 and ("process" in single or "item" in single):
        initial["plan"] = candidates[0]
        item = snapshot["plans"][candidates[0]].details["item"]
        units = {r.details["unit"] for r in snapshot["materials"].values() if r.details["item"] == item}
        for key in ("used", "waste"):
            if key in single:
                amount, unit = single[key]
                if units == {unit}:
                    initial[key] = amount
                else:
                    warnings.append("用料或报废单位与本款领料单位不能一一对应，请手填核实。")
    else:
        initial["plan"] = ""
        warnings.append("未能唯一确定工序，请选择工序并核实投入和报废数量。")
    missing = [label for k,label in LABELS.items() if not initial.get(k)]
    if missing:
        warnings.append("还需填写：" + "、".join(missing))
    return initial, list(dict.fromkeys(warnings))


def _withdrawal_note(note):
    # Accept a list of explicit commands only. Do not extract a command from a negation or question.
    if LINE_VOID.fullmatch(note):
        return True
    parts = [p.strip() for p in re.split(r"[,;。!、]", note) if p.strip()]
    return len(parts) > 1 and all(LINE_VOID.fullmatch(p) for p in parts)


def preview_lines(text, snapshot, today):
    """Only explicit line mode treats newlines as record boundaries."""
    lines = [(n, source.strip()) for n, source in enumerate(text.splitlines(), 1) if source.strip()]
    if not lines or len(lines) > 20 or len(text) > 1200:
        return [], ["请分批粘贴，每批 1 至 20 条、总计不超过 1200 字。"]
    rows = []
    for number, source in lines:
        values, notes = preview_text(source, snapshot, today)
        rows.append(dict(number=number, source=source, fields=values, notes=notes))
    # A correction on its own line can invalidate an otherwise complete entry.
    # Keep the source visible. Never apply the adjustment or combine two shifts.
    by_number = {row["number"]: row for row in rows}
    for index, row in enumerate(rows):
        note = normalize("NFKC", row["source"])
        if not row["notes"] or not (re.search(ADJUSTMENT, note) or _withdrawal_note(note)):
            continue
        numbers = set()
        for ref in re.finditer(LINE_REF, note):
            if ref[1]:
                number = int(_count(ref[1]))
                numbers.add(number)
                # With blank lines, 第N条 can mean the Nth entry or the displayed line.
                # Hold both possible readings for review. 第N行 always means the line.
                if ref[2] == "条" and 1 <= number <= len(rows):
                    numbers.add(rows[number - 1]["number"])
            elif index:
                numbers.add(rows[index - 1]["number"])
        for number in numbers:
            target = by_number.get(number)
            if target and not target["notes"]:
                target["fields"] = {}
                target["notes"].append(f"第 {row['number']} 行提到改动，请核对并重写本行后重新预览。")
    return rows, []
