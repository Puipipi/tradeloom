"""Read-side checks for posted payment details. No account or clock dependencies."""
from datetime import date
from decimal import Decimal, InvalidOperation


def valid_payment(data) -> bool:
    """Validate the three facts needed to classify and total one historical movement."""
    if not isinstance(data, dict) or data.get("direction") not in ("客户到账", "客户退款", "实际支出"):
        return False
    day = data.get("day")
    raw = data.get("amount")
    if not isinstance(day, str) or len(day) != 10 or not isinstance(raw, (str, int, float, Decimal)):
        return False
    try:
        posted = date.fromisoformat(day)
        amount = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        return False
    # Match trade_forms.date and number, including valid decimal exponent notation.
    return (posted.isoformat() == day and 2000 <= posted.year <= 2100
            and amount.is_finite() and Decimal("0.000001") <= amount <= 999999999
            and amount.as_tuple().exponent >= -6)
