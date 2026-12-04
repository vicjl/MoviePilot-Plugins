"""Compact display values; caches and accessible labels retain the full value."""
from decimal import Decimal, InvalidOperation


def _decimal(value):
    try:
        number = Decimal(str(value).replace(",", "").strip())
        return number if number.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def _compact(number):
    magnitude = abs(number)
    if magnitude >= Decimal("1e16"):
        return f"{number:.1e}"
    for unit, divisor in (("万亿", Decimal("1e12")), ("亿", Decimal("1e8")), ("万", Decimal("1e4"))):
        if magnitude >= divisor:
            return f"{number / divisor:.1f}{unit}"
    return str(int(number))


def format_bonus(value):
    number = _decimal(value)
    if number is None or number <= 0:
        return "-"
    return _compact(number) if number > 10000 else str(int(number))


def compact_stat(value):
    number = _decimal(value)
    if number is None or abs(number) < 1000000:
        return str(value)
    return _compact(number)
