"""Detect ambiguous fair-sheet product codes without rewriting the source workbook."""
from collections import defaultdict
import re
from unicodedata import normalize
from django.core.exceptions import ValidationError


_ERRORS = {"#null!", "#div/0!", "#value!", "#ref!", "#name?", "#num!", "#n/a", "#spill!", "#calc!"}


def canonical(value):
    return normalize("NFKC", value).strip().casefold()


def _uncertain_codes(upload, codes, records):
    """Check codes and identify cached form values in one bounded pass."""
    from openpyxl import load_workbook

    issues = {}
    by_row = {r["number"]: r for r in records}
    try:
        upload.seek(0)
        source = load_workbook(upload, read_only=True, keep_links=False, data_only=False)
        try:
            cells = source.worksheets[0].iter_rows(min_row=4, max_row=512, min_col=2, max_col=28)
            for n, row in enumerate(cells, 4):
                if n not in codes:
                    continue
                record = by_row.get(n)
                if record:
                    for index, column, key in ((4, "F", "old"), (12, "N", "per_box"), (26, "AB", "usage")):
                        if key in record["values"] and row[index].data_type == "f":
                            record["context"] += f" · {column}{n} 为公式上次保存的结果，请重新计算并核对"
                            if key in ("old", "usage"):
                                record.setdefault("cached_cost_columns", []).append(column)
                cell = row[0]
                if cell.data_type == "f":
                    issues[n] = "款号来自公式，计算结果可能已过期"
                elif cell.data_type in ("b", "d") or (
                    cell.data_type == "n" and (
                        cell.number_format not in ("General", "0", "@") or len(codes[n]) > 15
                    )
                ):
                    issues[n] = "款号含特殊数字格式或超长数字，可能丢失前导零或精度"
        finally:
            source.close()
    except Exception as exc:
        raise ValidationError("无法核对展会款号格式，请在副本中把核实后的款号填为文本。") from exc
    return issues


def audit_codes(val, records, source=None):
    """Check the numbering even on rows that only contain a pre-filled code."""
    codes = {n: val(n, 2) for n in range(4, 513) if val(n, 2)}
    uncertain = _uncertain_codes(source, codes, records) if source is not None and codes else {}
    keys = {n: canonical(code) for n, code in codes.items() if n not in uncertain}
    positions = defaultdict(list)
    notes, blocked = [], {}
    for n, key in keys.items():
        if key.startswith("=") or key in _ERRORS or not any(ch.isalnum() for ch in key):
            blocked[n] = "款号疑似公式、错误值或占位符"
            continue
        positions[key].append(n)
    if blocked:
        examples = "、".join(str(n) for n in list(blocked)[:6])
        notes.append(f"第 {examples} 行等共 {len(blocked)} 行款号疑似公式、错误值或占位符，请核对原表。")
    if uncertain:
        examples = "、".join(str(n) for n in list(uncertain)[:6])
        notes.append(f"第 {examples} 行等共 {len(uncertain)} 行款号含公式或特殊格式，请对照原表，核实后按文本填写。")
        blocked.update(uncertain)
    for ns in positions.values():
        if len(ns) < 2:
            continue
        examples = "、".join(f'第 {i} 行（带宽 {val(i, 5) or "未填"}）' for i in ns[:6])
        notes.append(f"{codes[ns[0]]} 重号，共 {len(ns)} 行：{examples}。请核实各款带宽与颜色。")
        for i in ns:
            blocked[i] = "款号重复"
    # A single jump in length is inconclusive. Require consecutive 8,9 then 10,11 under the same prefix.
    for n, code in keys.items():
        if code.startswith("=") or not code.endswith("9") or not re.fullmatch(r".+[0-9]{2}9", code):
            continue
        prefix = code[:-1]
        if (keys.get(n-1), keys.get(n+1), keys.get(n+2)) != (prefix+"8", prefix+"10", prefix+"11"):
            continue
        end = n
        while keys.get(end+1) == prefix + str(10 + end - n):
            end += 1
            blocked.setdefault(end, "疑似下拉错编")
        notes.append(f"第 {n} 行 {codes[n]} 后，第 {n+1} 至 {end} 行出现 {codes[n+1]} 至 {codes[end]}，"
                     "编号突然变长，疑似下拉错编。请核实原编号规则，只有款号的行不导入。")
    for row in records:
        n = row["number"]
        if n in blocked:
            row["context"] += f" · {blocked[n]}，带入时款号留空，请核实后选择或填写"
            row["values"].pop("item", None)
        elif keys.get(n, "").isdecimal():
            row["context"] += " · 纯数字款号请对照原表核实前导零和位数"
    if notes and records:
        records[0]["code_checks"] = notes
