"""Minimal, read-only projection of the current owner's order for local review."""
import re


# An expense line may contain a person's name or a free-text explanation.
# Only expose the fixed labels accepted by the local text preview.
_LINE = re.compile(
    r"([0-9]{1,9}(?:\.[0-9]{1,6})?)\s+"
    r"(货代费?|拖车费?|过磅费?|报关费?|装柜(?:劳务费?|费)|工资|包材费?|银行费用|银行手续费)"
)


def _lines(text):
    if text is None:
        return None
    if not isinstance(text, str):
        return []
    if not text.strip():
        return None
    result = []
    for line in text.splitlines():
        if line.strip():
            match = _LINE.fullmatch(line.strip())
            if not match:
                return []  # Uncomparable. Do not fall back to the total.
            result.append(list(match.groups()))
    return result


def expense_ledger(snapshot, currency):
    rows = []
    for key, entry in snapshot["disbursements"].items():
        if entry.get("direction") != "实际支出" or entry.get("currency", currency) != currency:
            continue
        reference = entry.get("ref")
        row = {"ref": reference if isinstance(reference, str) else ""}
        link = snapshot["links"].get(key)
        if link:
            row["supplier"] = "withdrawn" if link.get("target_bill") == "undo" else "linked"
        else:
            row.update(amount=entry.get("amount"), day=entry.get("day"),
                       category=entry.get("expense_type") or "", container=entry.get("container_no") or "",
                       lines=_lines(entry.get("expense_lines")))
        rows.append(row)
    return rows
