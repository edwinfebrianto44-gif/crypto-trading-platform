"""Numbers as people type them in Indonesian chat (docs/upgrade/TELEGRAM_COMMAND_DESIGN.md §5.1-5.2).

Results are ``Decimal``. Text that can be read two ways raises ``AmbiguousNumberError`` with both readings, so
the bot asks instead of guessing. Text that is not a number at all gives None.
"""

from __future__ import annotations

import re
from decimal import Decimal

MIN_CASH_IDR = Decimal(1000)
SUFFIXES: dict[str, int] = {
    "rb": 1_000,
    "ribu": 1_000,
    "k": 1_000,
    "jt": 1_000_000,
    "juta": 1_000_000,
    "m": 1_000_000_000,
    "miliar": 1_000_000_000,
    "milyar": 1_000_000_000,
}
SUFFIX_WORDS = frozenset(SUFFIXES)
_CURRENCY = re.compile(r"^(?:rp\.?|idr)|rupiah$|[.,]-$", re.IGNORECASE)
_AMOUNT = re.compile(r"(?P<num>\d[\d.,]*)(?P<suffix>rb|ribu|k|jt|juta|miliar|milyar|m)?", re.IGNORECASE)
_ALL = frozenset({"semua", "semuanya", "seluruh", "seluruhnya", "all"})
_HALF = frozenset({"setengah", "separuh"})


class AmbiguousNumberError(ValueError):
    """``text`` can be read as any of ``readings``; ``kind`` is "amount" (rupiah) or "quantity"."""

    def __init__(self, text: str, readings: tuple[Decimal, ...], kind: str = "amount") -> None:
        super().__init__(f"ambiguous number {text!r}")
        self.text = text
        self.readings = readings
        self.kind = kind


def _grouped(num: str, sep: str) -> bool:
    """``10.000`` / ``1,234,567``: thousands groups after a first group without a leading zero."""
    return re.fullmatch(rf"[1-9]\d{{0,2}}(?:{re.escape(sep)}\d{{3}})+", num) is not None


def _read(num: str) -> tuple[Decimal, bool] | None:
    """Digits with separators -> (value, read with a single decimal separator). None when malformed."""
    if num.isdigit():
        return Decimal(num), False
    has_dot, has_comma = "." in num, "," in num
    if has_dot and has_comma:
        # 1.234.567,89 or 1,234,567.89: the last separator is the decimal one.
        decimal_sep = num[max(num.rfind("."), num.rfind(","))]
        group_sep = "," if decimal_sep == "." else "."
        whole, _, frac = num.rpartition(decimal_sep)
        if not frac.isdigit() or decimal_sep in whole or not (whole.isdigit() or _grouped(whole, group_sep)):
            return None
        return Decimal(f"{whole.replace(group_sep, '')}.{frac}"), False
    sep = "." if has_dot else ","
    if _grouped(num, sep):
        return Decimal(num.replace(sep, "")), False
    whole, _, frac = num.partition(sep)
    if whole.isdigit() and frac.isdigit():
        return Decimal(f"{whole}.{frac}"), True
    return None


def parse_rupiah(
    text: str, *, minimum: Decimal | None = MIN_CASH_IDR, allow_decimal: bool = False
) -> Decimal | None:
    """A rupiah amount: ``10000``, ``Rp10.000``, ``10rb``, ``1,5jt``, ``2 M``, ``1.234.567,89``.

    ``minimum``: smaller results are ambiguous (``500`` may be Rp500 or Rp500.000). ``allow_decimal``: read
    ``1,5`` as 1.5 (prices of cheap coins) instead of asking whether it means Rp1,5 or Rp1.500.000.
    """
    cleaned = _CURRENCY.sub("", text.strip().replace(" ", ""))
    match = _AMOUNT.fullmatch(cleaned)
    if match is None:
        return None
    num, suffix = match["num"], (match["suffix"] or "").lower()
    if suffix:
        factor = Decimal(SUFFIXES[suffix])
        if re.fullmatch(r"\d+(?:[.,]\d{1,2})?", num):
            value = Decimal(num.replace(",", ".")) * factor
        elif re.fullmatch(r"[1-9]\d{0,2}[.,]\d{3}", num):  # 2.350rb: Rp2.350.000 or Rp2.350?
            whole = Decimal(num.replace(",", "").replace(".", "")) * factor
            raise AmbiguousNumberError(text, (whole, Decimal(num.replace(",", ".")) * factor))
        else:
            return None
    else:
        read = _read(num)
        if read is None:
            return None
        value, single_decimal = read
        if single_decimal and not allow_decimal:
            raise AmbiguousNumberError(text, (value, value * 1_000_000))
    if value <= 0:
        return None
    if minimum is not None and value < minimum:
        raise AmbiguousNumberError(text, (value, value * 1000))
    return value


def parse_price(text: str) -> Decimal | None:
    """Execution price per unit in rupiah. Decimals are allowed (``0,001234``), no minimum."""
    return parse_rupiah(text, minimum=None, allow_decimal=True)


def parse_quantity(text: str) -> Decimal | None:
    """Units of an asset: ``0,00012`` = ``0.00012``. ``1.234`` (exactly three decimals after a non-zero
    whole part) is ambiguous: 1234 or 1.234."""
    num = text.strip().replace(" ", "")
    if not re.fullmatch(r"\d[\d.,]*", num):
        return None
    if num.isdigit():
        value = Decimal(num)
    elif "." in num and "," in num:
        read = _read(num)
        if read is None:
            return None
        value = read[0]
    else:
        sep = "." if "." in num else ","
        parts = num.split(sep)
        if len(parts) > 2:
            if not _grouped(num, sep):
                return None
            value = Decimal(num.replace(sep, ""))
        else:
            whole, frac = parts
            if not whole.isdigit() or not frac.isdigit():
                return None
            if whole.lstrip("0") and len(frac) == 3:
                readings = (Decimal(whole + frac), Decimal(f"{whole}.{frac}"))
                raise AmbiguousNumberError(text, readings, kind="quantity")
            value = Decimal(f"{whole}.{frac}")
    return value if value > 0 else None


def parse_fraction(text: str) -> Decimal | None:
    """Share of a position: ``50%``, ``50 persen``, ``setengah`` = 0.5; ``semua`` = 1. None otherwise."""
    word = text.strip().lower().replace(" ", "")
    if word in _ALL:
        return Decimal(1)
    if word in _HALF:
        return Decimal("0.5")
    match = re.fullmatch(r"(\d+(?:[.,]\d+)?)(?:%|persen)", word)
    if match is None:
        return None
    percent = Decimal(match[1].replace(",", "."))
    if percent <= 0 or percent > 100:
        return None
    return percent / 100
