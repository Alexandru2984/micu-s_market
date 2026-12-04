"""Bound untrusted numeric filters before sending them to PostgreSQL."""

from decimal import Decimal, InvalidOperation

MAX_FILTER_PRICE = Decimal("99999999.99")


def parse_price_filter(raw_value):
    if raw_value in (None, ""):
        return None
    text = str(raw_value)
    if len(text) > 64:
        return None
    try:
        value = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    if not value.is_finite() or not 0 <= value <= MAX_FILTER_PRICE:
        return None
    return value
