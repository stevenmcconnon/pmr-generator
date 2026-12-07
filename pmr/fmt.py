"""Number formatting. Decimal with half-up rounding, so a displayed figure never depends on binary float noise."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

MISSING = "n/a"


def _round(x: float, dp: int) -> Decimal:
    d = Decimal(repr(float(x))).quantize(Decimal(1).scaleb(-dp), rounding=ROUND_HALF_UP)
    return d if d != 0 else abs(d)  # no "-0.0"


def pct(x: float | None, dp: int = 2) -> str:
    return MISSING if x is None else f"{_round(x, dp)}%"


def usd(x: float | None) -> str:
    if x is None:
        return MISSING
    d = _round(x, 0)
    return f"{'-' if d < 0 else ''}${abs(d):,}"


def usd_m(x: float | None, dp: int = 1) -> str:
    if x is None:
        return MISSING
    d = _round(x / 1e6, dp)
    return f"{'-' if d < 0 else ''}${abs(d):,}M"


def usd_bn(x: float | None, dp: int = 2) -> str:
    return MISSING if x is None else f"${_round(x / 1e9, dp):,} billion"


def plain(x: float | None, dp: int = 0) -> str:
    """Table style: thousands separators, negatives in parentheses."""
    if x is None:
        return ""
    d = _round(x, dp)
    return f"({abs(d):,})" if d < 0 else f"{d:,}"


def mult(x: float | None) -> str:
    return MISSING if x is None else f"{_round(x, 2)}x"


def count(x: float | None) -> str:
    return MISSING if x is None else f"{int(round(x)):,}"


def parse(display: str) -> tuple[float, float] | None:
    """Read a formatted figure back as (value, half a unit of its last shown digit), in source units.

    Used to check that what is printed still reconciles to the value it was formatted from.
    """
    m = re.search(r"\(?-?\$?\(?([\d,]+(?:\.(\d+))?)\)?\s*(billion|M|%|x)?", display)
    if not m or not re.search(r"\d", display):
        return None
    scale = {"billion": 1e9, "M": 1e6}.get(m.group(3) or "", 1.0)
    value = float(m.group(1).replace(",", "")) * scale
    negative = display.strip().startswith(("-", "(")) or "-$" in display or "($" in display
    half_unit = 0.5 * 10 ** -len(m.group(2) or "") * scale
    return (-value if negative else value), half_unit
