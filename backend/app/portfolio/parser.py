"""Trade commands and sentences in Indonesian (docs/upgrade/TELEGRAM_COMMAND_DESIGN.md §4-5).

``parse_command`` reads slash commands with a strict format; ``parse_text`` reads a few fixed sentence
patterns. Both are deterministic (no LLM). The result is an intent to execute, or a ``Problem`` that becomes
a question or a usage hint. Nothing ambiguous is guessed.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from app.core.timefmt import WIB
from app.portfolio.numbers import (
    SUFFIX_WORDS,
    AmbiguousNumberError,
    parse_fraction,
    parse_price,
    parse_quantity,
    parse_rupiah,
)

# Names people use for the assets they trade; any other 2-10 character symbol is accepted in slash commands.
ASSET_ALIASES: dict[str, str] = {
    "bitcoin": "BTC",
    "btc": "BTC",
    "ethereum": "ETH",
    "ether": "ETH",
    "eth": "ETH",
    "solana": "SOL",
    "sol": "SOL",
    "bnb": "BNB",
    "ripple": "XRP",
    "xrp": "XRP",
    "dogecoin": "DOGE",
    "doge": "DOGE",
    "cardano": "ADA",
    "ada": "ADA",
    "tether": "USDT",
    "usdt": "USDT",
}
SIM_WORDS = frozenset({"sim", "simulasi"})
REAL, SIMULATION = "utama", "simulasi"
HISTORY_DEFAULT, HISTORY_MAX = 10, 50
FUTURE_TOLERANCE = timedelta(minutes=5)
EARLIEST = datetime(2009, 1, 3, tzinfo=UTC)
_OPTIONS = {
    "beli": frozenset({"qty", "harga", "fee", "waktu"}),
    "jual": frozenset({"terima", "harga", "fee", "waktu"}),
    "lengkapi": frozenset({"qty", "harga", "fee", "terima"}),
}
_UNIT_WORDS = SUFFIX_WORDS | {"%", "persen"}
_NUMBERISH = re.compile(r"(?:\w+=)?(?:rp\.?|idr)?\d[\d.,]*", re.IGNORECASE)
_FILLERS = frozenset(
    {"di", "dengan", "sebesar", "senilai", "sebanyak", "rp", "idr", "koin", "coin", "sekitar"}
)
_TIME = re.compile(r"(\d{1,2})[:.](\d{2})")
_DATE_ISO = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")
_DATE_DMY = re.compile(r"(\d{1,2})[/-](\d{1,2})(?:[/-](\d{4}))?")


@dataclass(frozen=True, slots=True)
class Trade:
    side: str  # "buy" or "sell"
    asset: str
    portfolio: str = REAL
    cash_idr: Decimal | None = None  # buy: money spent (modal); sell: money received (terima)
    quantity: Decimal | None = None
    sell_fraction: Decimal | None = None
    price_idr: Decimal | None = None
    fee_idr: Decimal | None = None
    executed_at: datetime | None = None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class History:
    asset: str | None = None
    limit: int = HISTORY_DEFAULT
    portfolio: str = REAL


@dataclass(frozen=True, slots=True)
class Summary:
    name: str  # "modal", "portfolio", "profit" or "detail"
    portfolio: str = REAL
    asset: str | None = None


@dataclass(frozen=True, slots=True)
class Void:
    seq: int


@dataclass(frozen=True, slots=True)
class Complete:
    seq: int
    quantity: Decimal | None = None
    price_idr: Decimal | None = None
    fee_idr: Decimal | None = None
    cash_idr: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Note:
    asset: str
    text: str
    portfolio: str = REAL


@dataclass(frozen=True, slots=True)
class Problem:
    """Cannot act yet: ``reason`` selects the question or usage hint in the reply."""

    reason: str
    details: dict[str, Any] = field(default_factory=dict)


Intent = Trade | History | Summary | Void | Complete | Note


class _UsageError(Exception):
    def __init__(self, reason: str, **details: Any) -> None:
        super().__init__(reason)
        self.reason = reason
        self.details = details


def normalize_asset(token: str) -> str | None:
    """Alias or symbol (2-10 letters/digits, at least one letter), upper case."""
    word = token.strip()
    alias = ASSET_ALIASES.get(word.lower())
    if alias:
        return alias
    if re.fullmatch(r"[A-Za-z0-9]{2,10}", word) and re.search(r"[A-Za-z]", word):
        return word.upper()
    return None


def _known(token: str, known_assets: frozenset[str]) -> str | None:
    alias = ASSET_ALIASES.get(token.lower())
    if alias:
        return alias
    return token.upper() if token.upper() in known_assets else None


def _merge_units(tokens: list[str]) -> list[str]:
    """``10 rb`` -> ``10rb``, ``50 %`` -> ``50%``, ``Rp 10.000`` -> ``Rp10.000``."""
    out: list[str] = []
    for token in tokens:
        unit = bool(out) and token.lower() in _UNIT_WORDS and _NUMBERISH.fullmatch(out[-1]) is not None
        currency = bool(out) and out[-1].lower() in ("rp", "rp.", "idr") and token[:1].isdigit()
        if unit or currency:
            out[-1] += token
        else:
            out.append(token)
    return out


def _split_args(command: str, args: str) -> tuple[list[str], dict[str, str], bool, str | None]:
    """Positional tokens, ``key=value`` options, the ``sim`` flag, and ``catatan=`` (rest of the line)."""
    note = None
    simulation = False
    index = args.lower().find("catatan=")
    if index >= 0:
        rest = args[index + len("catatan=") :].strip()
        # "catatan=coba dulu sim": the trailing word is the simulation flag, as everywhere else.
        parts = rest.rsplit(maxsplit=1)
        if parts and parts[-1].lower() in SIM_WORDS:
            simulation = True
            rest = parts[0] if len(parts) == 2 else ""
        note = rest.strip() or None
        args = args[:index]
    allowed = _OPTIONS.get(command, frozenset())
    positional: list[str] = []
    options: dict[str, str] = {}
    for token in _merge_units(args.split()):
        key, equals, value = token.partition("=")
        if equals:
            key = key.lower()
            if key not in allowed:
                raise _UsageError("unknown_option", option=key)
            if key in options:
                raise _UsageError("duplicate_option", option=key)
            options[key] = value
        elif token.lower() in SIM_WORDS:
            simulation = True
        else:
            positional.append(token)
    if note is not None and command not in ("beli", "jual"):
        raise _UsageError("unknown_option", option="catatan")
    return positional, options, simulation, note


def parse_time(text: str, now: datetime) -> datetime | None:
    """``14:05`` (today), or a date (``09/12``, ``09/12/2026``, ``2026-12-09``, ``kemarin``) joined with
    ``T``, ``@`` or ``_`` to a time: ``09/12/2026_14:05``. A date alone is None. Times are WIB; the result is
    UTC."""
    raw = text.strip()
    local_now = now.astimezone(WIB)
    date_part: str
    time_part: str | None
    if split := re.fullmatch(r"(?P<date>.*?)[Tt@_](?P<time>\d{1,2}[:.]\d{2})", raw):
        date_part, time_part = split["date"], split["time"]
    elif _TIME.fullmatch(raw):
        date_part, time_part = "", raw
    else:
        date_part, time_part = raw, None
    if not date_part:
        year, month, day = local_now.year, local_now.month, local_now.day
    elif date_part.lower() == "kemarin":
        yesterday = local_now - timedelta(days=1)
        year, month, day = yesterday.year, yesterday.month, yesterday.day
    elif match := _DATE_ISO.fullmatch(date_part):
        year, month, day = int(match[1]), int(match[2]), int(match[3])
    elif match := _DATE_DMY.fullmatch(date_part):
        day, month = int(match[1]), int(match[2])
        year = int(match[3]) if match[3] else local_now.year
    else:
        return None
    if time_part is None:
        # A date without a time would have to be placed at some hour, which can reorder it against other
        # transactions that day; the user gives the time instead.
        return None
    clock = _TIME.fullmatch(time_part.strip())
    if clock is None:
        return None
    hour, minute = int(clock[1]), int(clock[2])
    try:
        return datetime(year, month, day, hour, minute, tzinfo=WIB).astimezone(UTC)
    except ValueError:
        return None


def _option(options: dict[str, str], key: str, read: Callable[[str], Any]) -> Any:
    if key not in options:
        return None
    value = read(options[key])
    if value is None:
        raise _UsageError("invalid_value", option=key, value=options[key][:40])
    return value


def _fee(text: str) -> Decimal | None:
    return parse_rupiah(text, minimum=None, allow_decimal=True)


def _received(text: str) -> Decimal | None:
    return parse_rupiah(text, minimum=None)


def _executed_at(options: dict[str, str], now: datetime) -> datetime | None:
    if "waktu" not in options:
        return None
    moment = parse_time(options["waktu"], now)
    if moment is None or moment > now + FUTURE_TOLERANCE or moment < EARLIEST:
        raise _UsageError("invalid_time", value=options["waktu"][:40])
    return moment


def _asset(token: str) -> str:
    asset = normalize_asset(token)
    if asset is None:
        raise _UsageError("invalid_asset", value=token[:20])
    return asset


def _buy(args: str, now: datetime) -> Trade:
    positional, options, simulation, note = _split_args("beli", args)
    if len(positional) != 2:
        raise _UsageError("usage")
    asset = _asset(positional[0])
    cash = parse_rupiah(positional[1])
    if cash is None:
        raise _UsageError("invalid_amount", value=positional[1][:40])
    return Trade(
        side="buy",
        asset=asset,
        portfolio=SIMULATION if simulation else REAL,
        cash_idr=cash,
        quantity=_option(options, "qty", parse_quantity),
        price_idr=_option(options, "harga", parse_price),
        fee_idr=_option(options, "fee", _fee),
        executed_at=_executed_at(options, now),
        note=note,
    )


def _sell(args: str, now: datetime) -> Trade | Problem:
    positional, options, simulation, note = _split_args("jual", args)
    if len(positional) != 2:
        raise _UsageError("usage")
    asset = _asset(positional[0])
    amount = positional[1]
    if amount.lower() == "sebagian":
        return Problem("ask_sell_amount", {"asset": asset})
    fraction = parse_fraction(amount)
    quantity = None
    if fraction is None:
        quantity = parse_quantity(amount)
        if quantity is None:
            raise _UsageError("invalid_amount", value=amount[:40])
    return Trade(
        side="sell",
        asset=asset,
        portfolio=SIMULATION if simulation else REAL,
        cash_idr=_option(options, "terima", _received),
        quantity=quantity,
        sell_fraction=fraction,
        price_idr=_option(options, "harga", parse_price),
        fee_idr=_option(options, "fee", _fee),
        executed_at=_executed_at(options, now),
        note=note,
    )


def _seq(token: str) -> int:
    digits = token.lstrip("#")
    if not digits.isdigit() or int(digits) <= 0:
        raise _UsageError("invalid_id", value=token[:20])
    return int(digits)


def _history(args: str) -> History:
    positional, _, simulation, _ = _split_args("riwayat", args)
    asset, limit = None, HISTORY_DEFAULT
    for token in positional:
        if token.isdigit():
            limit = min(max(int(token), 1), HISTORY_MAX)
        else:
            asset = _asset(token)
    return History(asset=asset, limit=limit, portfolio=SIMULATION if simulation else REAL)


def _complete(args: str) -> Complete:
    positional, options, _, _ = _split_args("lengkapi", args)
    if len(positional) != 1 or not options:
        raise _UsageError("usage")
    return Complete(
        seq=_seq(positional[0]),
        quantity=_option(options, "qty", parse_quantity),
        price_idr=_option(options, "harga", parse_price),
        fee_idr=_option(options, "fee", _fee),
        cash_idr=_option(options, "terima", _received),
    )


def _note(args: str) -> Note:
    head, _, rest = args.strip().partition(" ")
    words = rest.split()
    simulation = bool(words) and words[-1].lower() in SIM_WORDS
    text = " ".join(words[:-1] if simulation else words).strip()
    if not head or not text:
        raise _UsageError("usage")
    return Note(asset=_asset(head), text=text[:2000], portfolio=SIMULATION if simulation else REAL)


def parse_command(name: str, args: str, *, now: datetime) -> Intent | Problem:
    """``name`` is one of ``PORTFOLIO_COMMANDS``; ``args`` is the text after the command."""
    try:
        if name == "beli":
            return _buy(args, now)
        if name == "jual":
            return _sell(args, now)
        if name == "riwayat":
            return _history(args)
        if name in ("modal", "portfolio", "profit"):
            positional, _, simulation, _ = _split_args(name, args)
            if positional:
                raise _UsageError("usage")
            return Summary(name, SIMULATION if simulation else REAL)
        if name == "detail":
            positional, _, simulation, _ = _split_args(name, args)
            if len(positional) != 1:
                raise _UsageError("usage")
            return Summary("detail", SIMULATION if simulation else REAL, _asset(positional[0]))
        if name == "hapus_transaksi":
            positional, _, _, _ = _split_args(name, args)
            if len(positional) != 1:
                raise _UsageError("usage")
            return Void(_seq(positional[0]))
        if name == "lengkapi":
            return _complete(args)
        if name == "catat":
            return _note(args)
    except AmbiguousNumberError as exc:
        return _ambiguous(name, exc)
    except _UsageError as exc:
        return Problem(exc.reason, {"command": name, **exc.details})
    raise ValueError(f"not a portfolio command: {name}")


def plain(value: Decimal) -> str:
    """``1500000`` instead of ``1500000.0`` or ``1.5E+6``."""
    return format(value.normalize(), "f")


def _ambiguous(command: str, exc: AmbiguousNumberError) -> Problem:
    readings = [plain(r) for r in exc.readings]
    return Problem(
        "ambiguous_number",
        {"command": command, "text": exc.text[:40], "kind": exc.kind, "readings": readings},
    )


def _clean_sentence(text: str) -> str:
    sentence = re.sub(r"[?!.]+$", "", text.strip().lower())
    return re.sub(r"\s+", " ", sentence)


def _take_keyword_values(tokens: list[str], keywords: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    """Remove ``harga 52jt`` / ``terima 6000`` pairs; returns the other tokens and {role: value}."""
    rest: list[str] = []
    values: dict[str, str] = {}
    index = 0
    while index < len(tokens):
        role = keywords.get(tokens[index])
        if role and index + 1 < len(tokens) and role not in values:
            values[role] = tokens[index + 1]
            index += 2
            continue
        rest.append(tokens[index])
        index += 1
    return rest, values


def _text_buy(rest_text: str, known_assets: frozenset[str], portfolio: str) -> Trade | Problem:
    tokens = [t for t in _merge_units(rest_text.split()) if t not in _FILLERS and t not in SIM_WORDS]
    tokens, values = _take_keyword_values(
        tokens, {"harga": "price", "seharga": "price", "dapat": "quantity", "dapet": "quantity"}
    )
    assets = {a for a in (_known(t, known_assets) for t in tokens) if a}
    amounts = [t for t in tokens if _known(t, known_assets) is None]
    if len(assets) != 1:
        return Problem("text_unclear")
    asset = assets.pop()
    if not amounts:
        return Problem("ask_buy_amount", {"asset": asset})
    if len(amounts) > 1:
        return Problem("text_unclear")
    cash = parse_rupiah(amounts[0])
    price = parse_price(values["price"]) if "price" in values else None
    quantity = parse_quantity(values["quantity"]) if "quantity" in values else None
    if cash is None or ("price" in values and price is None) or ("quantity" in values and quantity is None):
        return Problem("text_unclear")
    return Trade(
        side="buy", asset=asset, portfolio=portfolio, cash_idr=cash, quantity=quantity, price_idr=price
    )


def _text_sell(rest_text: str, known_assets: frozenset[str], portfolio: str) -> Trade | Problem:
    tokens = [t for t in _merge_units(rest_text.split()) if t not in _FILLERS and t not in SIM_WORDS]
    tokens, values = _take_keyword_values(
        tokens, {"harga": "price", "seharga": "price", "terima": "cash", "dapat": "cash", "dapet": "cash"}
    )
    assets = {a for a in (_known(t, known_assets) for t in tokens) if a}
    amounts = [t for t in tokens if _known(t, known_assets) is None]
    if len(assets) != 1 or len(amounts) > 1:
        return Problem("text_unclear")
    asset = assets.pop()
    if not amounts or amounts[0] == "sebagian":
        return Problem("ask_sell_amount", {"asset": asset})
    fraction = parse_fraction(amounts[0])
    quantity = None if fraction is not None else parse_quantity(amounts[0])
    cash = _received(values["cash"]) if "cash" in values else None
    price = parse_price(values["price"]) if "price" in values else None
    if (fraction is None and quantity is None) or ("cash" in values and cash is None):
        return Problem("text_unclear")
    if "price" in values and price is None:
        return Problem("text_unclear")
    return Trade(
        side="sell",
        asset=asset,
        portfolio=portfolio,
        cash_idr=cash,
        quantity=quantity,
        sell_fraction=fraction,
        price_idr=price,
    )


def parse_text(text: str, *, known_assets: frozenset[str]) -> Intent | Problem | None:
    """A sentence from §5.4, or None when it matches no pattern. Trades from sentences always need the
    user's confirmation before they are recorded."""
    sentence = _clean_sentence(text)
    portfolio = SIMULATION if any(word in SIM_WORDS for word in sentence.split()) else REAL
    try:
        if re.search(r"\bberapa\b.*\bmodal\b", sentence) or re.fullmatch(r"modal(?: saya)?", sentence):
            return Summary("modal", portfolio)
        if match := re.fullmatch(r"(?:(?:saya|aku) )?(?:membeli|beli|buy|tambah) (?P<rest>.+)", sentence):
            return _text_buy(match["rest"], known_assets, portfolio)
        if match := re.fullmatch(
            r"(?:(?:saya|aku) )?(?:menjual|jual|sell|lepas|cut ?loss|take ?profit) (?P<rest>.+)", sentence
        ):
            return _text_sell(match["rest"], known_assets, portfolio)
        if re.search(r"\b(?:portofolio|portfolio|porto)\b", sentence):
            return Summary("portfolio", portfolio)
        if re.search(r"\b(?:riwayat|history)\b", sentence):
            return History(portfolio=portfolio)
        if re.search(r"\b(?:profit|untung|rugi|cuan)\b", sentence):
            return Summary("profit", portfolio)
        if match := re.fullmatch(r"(?:detail|gimana|bagaimana) (?P<asset>\S+)", sentence):
            asset = _known(match["asset"], known_assets)
            if asset:
                return Summary("detail", portfolio, asset)
    except AmbiguousNumberError as exc:
        return _ambiguous("text", exc)
    return None
