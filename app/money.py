"""Money helpers. Amounts are integer micro-dollars; never floats."""
from __future__ import annotations

from decimal import ROUND_DOWN, Decimal, InvalidOperation

MICRO = 1_000_000
MAX_MICRO = 10**15  # $1,000,000,000


class MoneyError(ValueError):
    pass


def to_micro(value: str | int | Decimal) -> int:
    """Parse '12.5' / '$12.50' / Decimal into micro-dollars (rounded down to 1e-6)."""
    if isinstance(value, int):
        return value * MICRO
    s = str(value).strip().replace("$", "").replace(",", "")
    if s == "":
        raise MoneyError("empty amount")
    try:
        d = Decimal(s)
    except InvalidOperation as e:
        raise MoneyError(f"invalid amount: {value!r}") from e
    if not d.is_finite():
        raise MoneyError("invalid amount")
    out = int((d * MICRO).quantize(Decimal(1), rounding=ROUND_DOWN))
    if abs(out) > MAX_MICRO:  # keeps values inside BIGINT on SQLite and PostgreSQL
        raise MoneyError("amount too large")
    return out


def to_decimal(micro: int) -> Decimal:
    return (Decimal(int(micro)) / MICRO).quantize(Decimal("0.000001"))


def fmt(micro: int | None, places: int = 2) -> str:
    """Display: $1.23 (more places shown automatically for tiny amounts)."""
    micro = int(micro or 0)
    d = Decimal(micro) / MICRO
    if places == 2 and micro != 0 and abs(micro) < 10_000:  # < $0.01
        places = 4 if abs(micro) >= 100 else 6
    q = Decimal(1).scaleb(-places)
    sign = "-" if d < 0 else ""
    return f"{sign}${abs(d).quantize(q, rounding=ROUND_DOWN):,}"


def plain(micro: int | None, places: int = 2) -> str:
    """Plain decimal string for form inputs, e.g. '5.00'."""
    d = Decimal(int(micro or 0)) / MICRO
    return str(d.quantize(Decimal(1).scaleb(-places), rounding=ROUND_DOWN))


def per_view(rate_per_1000_micro: int) -> int:
    """Earning for one view from a per-1000 rate (integer floor)."""
    return int(rate_per_1000_micro) // 1000


def percent_of(amount_micro: int, percent: str | Decimal) -> int:
    d = Decimal(str(percent))
    return int((Decimal(int(amount_micro)) * d / 100).quantize(Decimal(1), rounding=ROUND_DOWN))
