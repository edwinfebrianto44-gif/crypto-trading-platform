"""Messages of the orchestrator and the analysis agents (SPEC M4-M11 §B.3, §B.6-§B.8).

Templates A (``opportunity_report``), B (``risk_level_changed``), C (``report_portfolio_daily``) and D
(``news_critical``; ``news_important`` is its unconfirmed variant) follow
docs/upgrade/TELEGRAM_COMMAND_DESIGN.md §8. The digest, the P1 catch-up, ``/contoh``, ``/watchlist``, the
market move and the risk reminder follow the SPEC skeletons. The data are the TypedDicts of ``contracts.py``;
each renderer's docstring names the keys it reads inside their free-form dictionaries.

- Every dynamic value goes through ``esc``; free text is clipped first. Unknown values read "belum diketahui",
  missing inputs "belum tersedia". Templates format numbers; they never compute or guess them.
- A renderer shortens its lists ("… dan N lainnya") until the message fits Telegram's 4096 characters, so
  ``templates.fit_lines`` does not have to cut lines.
- A, B and D end with ``DISCLAIMER``. Risk messages never contain "jual sekarang" (NO PANIC SELL): template B
  writes the exit estimate as "setelah biaya keluar (perkiraan)".
- Malformed numbers and timestamps without a time zone raise ``ValueError`` (a permanent render error).

``templates.py`` imports this module for ``ANALYSIS_RENDERERS``, so ``templates.format_number`` and
``templates.format_price`` are imported when called, not at module level.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.timefmt import WIB, format_date_wib, format_duration, format_wib
from app.notifier.contracts import DetailContext
from app.notifier.messages import NotificationKind
from app.notifier.portfolio_templates import (
    ARROW,
    MINUS,
    REFERENCES_NOTE,
    TIMES,
    esc,
    idr,
    pct,
    price,
    qty,
)
from app.notifier.telegram import MAX_MESSAGE_LENGTH

Renderer = Callable[[Mapping[str, Any], datetime], list[str]]
Summary = Callable[[Mapping[str, Any], datetime | None], list[str]]

DISCLAIMER = "Informasi, bukan saran. Keputusan dan eksekusi di tangan Anda."
NOT_AN_ORDER = "Bukan perintah jual. Sistem tidak memasang order."
UNKNOWN = "belum diketahui"
UNAVAILABLE = "belum tersedia"
NO_EVIDENCE = "Statistik historis: belum cukup bukti"
SIGMA = "σ"  # noqa: RUF001 - Greek sigma on purpose
EN_DASH = "–"  # noqa: RUF001 - typographic en dash on purpose, for ranges
BACK_ARROW = "←"
YES_MARK, NO_MARK, UNKNOWN_MARK = "✔", "✖", "?"
# Entries per list, longest first; a renderer takes the first that keeps the message within Telegram's limit.
# The first value shows every entry.
LIST_CAPS = (1000, 50, 20, 10, 5, 3, 1, 0)
SOURCES_SHOWN = 4
CHECKS_PER_LINE = 4
# Free text from producers and feeds is clipped to this many characters before escaping.
TITLE_LIMIT = 300
TEXT_LIMIT = 120
URL_LIMIT = 500
WEEKDAYS = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
TIMEFRAME_ORDER = ("1m", "5m", "15m", "1h", "4h", "1d")

# --- risk (template B, reminder, /detail) -------------------------------------------------------------

LEVEL_RANK = {"NORMAL": 0, "WATCH": 1, "ELEVATED": 2, "HIGH": 3, "CRITICAL": 4}
LEVEL_TEXT = {
    "NORMAL": "NORMAL",
    "WATCH": "WATCH",
    "ELEVATED": "ELEVATED RISK",
    "HIGH": "HIGH RISK",
    "CRITICAL": "CRITICAL RISK",
    "INSUFFICIENT": "BELUM CUKUP BUKTI",
}
LEVEL_ICON = {"NORMAL": "🟢", "WATCH": "🟡", "ELEVATED": "🟠", "HIGH": "🔴", "CRITICAL": "🚨"}
# risk_rules v1: the topic of each question; the mark in front of it is the answer.
RISK_CHECK_TEXT = {
    "candle_close_drop": "candle 1h close turun",
    "support_break": "support tembus",
    "beyond_noise": "gerak di luar noise",
    "selling_pressure": "volume jual",
    "higher_tf_weak": "4h melemah",
    "weaker_than_market": "lebih lemah dari pasar",
    "risk_off": "pasar risk-off",
    "verified_bad_news": "berita negatif terverifikasi",
    "liquidity_worse": "likuiditas menipis",
    "position_impact": "dampak besar ke posisi",
}
# Why a question has no answer ("tidak diketahui").
RISK_UNKNOWN_TEXT = {
    "candle_close_drop": "candle 1h belum cukup",
    "support_break": "support terverifikasi belum ada",
    "beyond_noise": "histori return 1h belum cukup",
    "selling_pressure": "data taker belum ada",
    "higher_tf_weak": "candle 4h belum cukup",
    "weaker_than_market": "return 24 jam belum ada",
    "risk_off": "data pasar belum ada",
    "verified_bad_news": "berita: layanan berita tidak aktif",
    "liquidity_worse": "snapshot order book belum ada",
    "position_impact": "kuantitas posisi belum diisi",
}
# Data-gate gaps (SPEC §B.6); other entries of ``insufficient`` are shown as given.
MISSING_TEXT = {
    "price_missing": "harga referensi belum ada",
    "price_stale": "harga referensi utama lebih tua dari 180 detik",
    "price_mismatch": "IDX dan BUSD berselisih lebih dari 1,5%",
    "warmup": "indikator 1h belum stabil (kurang dari 150 candle)",
    "no_usdt_market": "tidak ada pasar Binance USDT untuk aset ini",
}
SCENARIO_TEXT = {"normal": "Normal", "bearish": "Bearish", "severe": "Severe", "recovery": "Recovery"}
TREND_TEXT = {"up": "naik", "down": "turun", "flat": "datar", "neutral": "datar"}

# --- market move ------------------------------------------------------------------------------------------

SEVERITY_RANK = {"MODERATE": 1, "HIGH": 2, "EXTREME": 3}
SEVERITY_ICON = {"MODERATE": "🟡", "HIGH": "🟠", "EXTREME": "🔴"}
DIRECTION_TEXT = {"up": "naik", "down": "turun"}
CROSS_CHECK_SOURCE = {"okx": "OKX", "coingecko": "CoinGecko"}

# --- opportunity (template A) -----------------------------------------------------------------------------

LOCATION_TEXT = {"support": "support", "resistance": "resistance", "neutral": "area netral"}
# The 9 context checks (SPEC §B.4), used when a check comes without its own text.
OPPORTUNITY_CHECK_TEXT = {
    "near_sr": "dekat support",
    "prior_trend": "tren sebelumnya sesuai pola",
    "volume": "volume",
    "rsi": "RSI",
    "macd": "MACD histogram naik",
    "ema": "posisi terhadap EMA",
    "size": "ukuran body",
    "mtf": "candle timeframe lebih tinggi",
    "regime": "volatilitas normal",
}

# --- news (template D) ------------------------------------------------------------------------------------

IMPACT_TEXT = {"VERY_NEGATIVE": "VERY NEGATIVE", "VERY_POSITIVE": "VERY POSITIVE"}
CATEGORY_TEXT = {
    "rates_central_banks": "suku bunga dan bank sentral",
    "inflation_macro_data": "data inflasi dan makro",
    "regulation_enforcement": "regulasi dan penegakan hukum",
    "geopolitics_sanctions": "geopolitik dan sanksi",
    "exchange_operations": "operasional exchange",
    "security_exploits": "keamanan dan exploit",
    "etf_institutional_adoption": "ETF dan adopsi institusi",
    "equities_global_risk": "saham dan risiko global",
    "crypto_asset_specific": "aset kripto tertentu",
}
ASSESSED_TEXT = {"rules": "aturan (tanpa LLM)", "llm": "LLM", "rules+llm": "aturan + LLM"}
EXCHANGE_TEXT = {
    "binance": "Binance",
    "indodax": "Indodax",
    "ajaib": "Ajaib",
    "tether": "Tether",
    "coinbase": "Coinbase",
    "okx": "OKX",
    "bybit": "Bybit",
    "kraken": "Kraken",
}
UNCONFIRMED_LINE = "⚠️ BELUM TERKONFIRMASI, jangan bertindak hanya berdasarkan ini"

# --- report C, /contoh, /watchlist ------------------------------------------------------------------------

INCOMPLETE_TEXT = {
    "quantity": "menunggu kuantitas",
    "cash": "menunggu uang diterima",
    "price": "menunggu harga",
}
SAMPLE_ALIASES = ("risiko", "peluang", "berita", "laporan", "digest", "pasar")
SAMPLE_CHOICES = "Lihat contoh: /contoh " + " · ".join(SAMPLE_ALIASES)
KIND_TEXT = {
    NotificationKind.RISK_LEVEL_CHANGED: "risiko portofolio (B)",
    NotificationKind.RISK_REMINDER: "pengingat risiko",
    NotificationKind.OPPORTUNITY_REPORT: "peluang pasar (A)",
    NotificationKind.NEWS_CRITICAL: "berita kritis (D)",
    NotificationKind.NEWS_IMPORTANT: "berita belum terkonfirmasi",
    NotificationKind.REPORT_PORTFOLIO_DAILY: "laporan portofolio harian (C)",
    NotificationKind.DIGEST: "digest",
    NotificationKind.P1_CATCHUP: "pesan P1 tertunda",
    NotificationKind.MARKET_MOVE: "pergerakan pasar",
    NotificationKind.COMMUNITY_SPIKE: "lonjakan mention komunitas",
    NotificationKind.REPLY_SAMPLES: "balasan /contoh",
    NotificationKind.REPLY_WATCHLIST: "balasan /watchlist",
    NotificationKind.REPLY_CHART: "grafik",
}
WATCH_SOURCES = (("user", "Pengguna"), ("holding", "Dipegang"), ("seed", "Bawaan"), ("universe", "Universe"))
WATCHLIST_USAGE = "Ubah: /watchlist tambah ASET · /watchlist hapus ASET (hanya entri pengguna)"
WATCHLIST_PROBLEM_TEXT = {
    "unknown_asset": "Aset {asset} belum dikenal: tidak ada pasar Binance {asset}USDT.",
    "not_user_entry": "{asset} bukan entri pengguna, jadi tidak bisa dihapus lewat /watchlist.",
    "already_listed": "{asset} sudah ada di watchlist.",
    "not_listed": "{asset} tidak ada di watchlist.",
    "invalid_asset": "Aset tidak valid. Pakai simbol 2-15 huruf/angka, misalnya SOL.",
    "usage": "Format: /watchlist · /watchlist tambah ASET · /watchlist hapus ASET",
    "expired": "Tombol ini sudah kedaluwarsa. Watchlist tidak berubah.",
    "cancelled": "Dibatalkan. Watchlist tidak berubah.",
}


# --- formatting helpers -----------------------------------------------------------------------------------


def _number(value: float, decimals: int) -> str:
    """``templates.format_number``: ``47.842,68``."""
    from app.notifier.templates import format_number  # import cycle: templates.py imports this module

    return format_number(value, decimals)


def _usdt(value: float) -> str:
    """``templates.format_price`` (decimals by magnitude), as in the market alerts."""
    from app.notifier.templates import format_price  # import cycle: templates.py imports this module

    return format_price(value)


def _dec(value: Any) -> Decimal | None:
    """A decimal string or number from the data; None when missing. Malformed values raise ValueError."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"not a number: {value!r}")
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f"not a number: {value!r}") from exc
    if not number.is_finite():
        raise ValueError(f"not a finite number: {value!r}")
    return number


def _float(value: Any) -> float | None:
    number = _dec(value)
    return None if number is None else float(number)


def _int(value: Any) -> int | None:
    number = _dec(value)
    return None if number is None else int(number)


def _time(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if moment.tzinfo is None:
        raise ValueError("timestamps in notification data must include a time zone")
    return moment


def _rp(value: Any, *, signed: bool = False) -> str:
    """Rupiah (``idr``): ``Rp10.000``; signed ``+Rp1.000``."""
    number = _dec(value)
    return UNKNOWN if number is None else idr(number, signed=signed)


def _px(value: Any) -> str:
    """Price per unit (``price``): ``Rp1.452.000.000``, ``Rp0,001234``."""
    number = _dec(value)
    return UNKNOWN if number is None else price(number)


def _signed(value: Any, decimals: int = 1) -> str:
    """Signed percent (``pct``): ``+2,4%``, or the typographic minus and ``3,2%``."""
    number = _dec(value)
    return UNKNOWN if number is None else pct(number, decimals=decimals)


def _num(value: Any, decimals: int = 1) -> str:
    """Plain number (``format_number``): ``1,8``, ``18.414``; the typographic minus below zero."""
    number = _float(value)
    if number is None:
        return UNKNOWN
    sign = MINUS if round(number, decimals) < 0 else ""
    return sign + _number(abs(number), decimals)


def _percent(value: Any, decimals: int = 1) -> str:
    """Unsigned percent: ``28%``, ``0,30%``."""
    text = _num(value, decimals)
    return text if text == UNKNOWN else f"{text}%"


def _ratio_pct(section: Mapping[str, Any], key: str) -> float | None:
    """``key`` as a ratio (``fee: 0.003``) or ``<key>_pct`` in percent (``fee_pct: 0.3``), in percent."""
    if section.get(f"{key}_pct") is not None:
        return _float(section[f"{key}_pct"])
    ratio = _float(section.get(key))
    return None if ratio is None else ratio * 100


def _when(value: Any) -> str:
    """``09 Des 2026 14:20 WIB``."""
    moment = _time(value)
    return UNKNOWN if moment is None else format_wib(moment, with_utc=False)


def _clock(value: Any, reference: datetime | None = None) -> str:
    """``14:20 WIB``, with the day (``10 Des 03:00 WIB``) when it is not the WIB day of ``reference``."""
    moment = _time(value)
    if moment is None:
        return UNKNOWN
    local = moment.astimezone(WIB)
    if reference is not None and local.date() != reference.astimezone(WIB).date():
        return f"{format_date_wib(moment)[:-5]} {local:%H:%M} WIB"
    return f"{local:%H:%M} WIB"


def _age(seconds: Any) -> str:
    """Age of a price: ``15 dtk`` below a minute, otherwise ``3 menit 10 detik``."""
    value = _float(seconds)
    if value is None:
        return UNKNOWN
    return f"{max(0, round(value))} dtk" if value < 60 else format_duration(value)


def _text(value: Any, limit: int = TEXT_LIMIT) -> str:
    """Escaped free text on one line, clipped to ``limit`` characters; UNKNOWN when empty."""
    text = " ".join(str(value).split()) if value is not None else ""
    if not text:
        return UNKNOWN
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return esc(text)


def _section(data: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = data.get(key)
    return value if isinstance(value, Mapping) else {}


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    if not isinstance(value, list | tuple):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _strings(value: Any) -> list[str]:
    if not isinstance(value, list | tuple):
        return []
    return [str(item) for item in value if item is not None and str(item).strip()]


def _capped(lines: Sequence[str], cap: int) -> list[str]:
    """The first ``cap`` lines and "… dan N lainnya" for the rest."""
    if len(lines) <= cap:
        return list(lines)
    return [*lines[:cap], f"… dan {len(lines) - cap} lainnya"]


def _joined(parts: Sequence[str], cap: int, separator: str = ", ") -> str:
    """Parts on one line; at least one is shown, the rest are counted."""
    cap = max(cap, 1)
    text = separator.join(parts[:cap])
    return text if len(parts) <= cap else f"{text} … dan {len(parts) - cap} lainnya"


def _fitted(build: Callable[[int], list[str]]) -> list[str]:
    lines: list[str] = []
    for cap in LIST_CAPS:
        lines = build(cap)
        if len("\n".join(lines)) <= MAX_MESSAGE_LENGTH:
            break
    return lines


def _asset(data: Mapping[str, Any]) -> str:
    return _text(data.get("asset"), 20)


def _command_asset(data: Mapping[str, Any]) -> str:
    """The asset for a command hint (``/catat BTC ...``); ``ASET`` when unknown."""
    asset = _asset(data)
    return "ASET" if asset == UNKNOWN else asset


def _kind_text(kind: str) -> str:
    """Escaped label of a notification kind value."""
    try:
        known = NotificationKind(kind)
    except ValueError:
        return _text(kind, 40)
    return KIND_TEXT.get(known, known.value)


def _price_ref(ref: Mapping[str, Any]) -> str:
    """``IDX Rp1.452.000.000 (umur 15 dtk)``; a stale price says so."""
    state = "basi, umur" if ref.get("stale") else "umur"
    return f"{_text(ref.get('ref'), 10)} {_px(ref.get('price_idr'))} ({state} {_age(ref.get('age_s'))})"


def _prices_line(prices: Sequence[Mapping[str, Any]], difference: Any, *, with_price: bool) -> str:
    """``prices[0]`` is the primary reference. The IDX vs BUSD difference goes to the first other IDX or BUSD
    entry: ``BUSD selisih +0,10%`` (template B) or ``BUSD Rp2.346.900 (selisih +0,17%)`` (template A)."""
    if not prices:
        return f"Harga: {UNAVAILABLE}"
    parts = [_price_ref(prices[0])]
    gap = None if _float(difference) is None else f"selisih {_signed(difference, 2)}"
    for other in prices[1:]:
        ref = str(other.get("ref") or "")
        if gap and ref in ("IDX", "BUSD"):
            parts.append(f"{ref} {_px(other.get('price_idr'))} ({gap})" if with_price else f"{ref} {gap}")
            gap = None
        else:
            parts.append(_price_ref(other))
    return "Harga: " + " · ".join(parts)


def _url(value: Any) -> str | None:
    """A web link as plain text (Telegram links it); None for anything but a short http(s) URL."""
    url = str(value or "").strip()
    if not url.startswith(("https://", "http://")) or len(url) > URL_LIMIT or any(c.isspace() for c in url):
        return None
    return esc(url)


# --- template B, reminder ---------------------------------------------------------------------------------


def _level(data: Mapping[str, Any]) -> str:
    """The risk level; a missing level counts as INSUFFICIENT (nothing can be concluded)."""
    return str(data.get("level") or "INSUFFICIENT").upper()


def _level_text(level: str) -> str:
    return LEVEL_TEXT.get(level) or _text(level, 20)


def _level_change(level: str, previous: Any) -> str:
    """`` (naik dari ELEVATED)`` or `` (turun dari HIGH)``; empty without a different previous level."""
    old = str(previous or "").upper()
    if not old or old == level:
        return ""
    if level in LEVEL_RANK and old in LEVEL_RANK:
        verb = "naik" if LEVEL_RANK[level] > LEVEL_RANK[old] else "turun"
        return f" ({verb} dari {old})"
    return f" (sebelumnya {_level_text(old)})"


def _evaluated_line(data: Mapping[str, Any]) -> str:
    moment = _when(data.get("evaluated_at"))
    return f"Waktu evaluasi: {UNKNOWN}" if moment == UNKNOWN else moment


def _position_line(data: Mapping[str, Any]) -> str:
    quantity = _dec(data.get("quantity"))
    held = f"jumlah {UNKNOWN}" if quantity is None else f"{qty(quantity)} {_asset(data)}"
    return (
        f"Posisi: {held} · modal {_rp(data.get('cost_basis_idr'))} · "
        f"rata-rata {_px(data.get('avg_cost_idr'))}"
    )


def _pnl_line(data: Mapping[str, Any]) -> str:
    share = data.get("unrealized_pct")
    percent = f" ({_signed(share)})" if _float(share) is not None else ""
    return (
        f"P/L belum terealisasi: {_rp(data.get('unrealized_idr'), signed=True)}{percent} · "
        f"setelah biaya keluar (perkiraan): {_rp(data.get('exit_pnl_idr'), signed=True)}"
    )


def _answer_counts(data: Mapping[str, Any]) -> tuple[int, int, int]:
    """(yes, no, unknown) from ``counts``, else counted in ``checklist``."""
    counts = _section(data, "counts")
    answers = [check.get("answer") for check in _mappings(data.get("checklist"))]
    counted = {
        "yes": answers.count("yes"),
        "no": answers.count("no"),
        "unknown": sum(1 for answer in answers if answer not in ("yes", "no")),
    }
    for key in counted:
        given = _int(counts.get(key))
        if given is not None:
            counted[key] = given
    return counted["yes"], counted["no"], counted["unknown"]


def _answers_line(data: Mapping[str, Any]) -> str | None:
    yes, no, unknown = _answer_counts(data)
    total = len(_mappings(data.get("checklist"))) or yes + no + unknown
    if not total:
        return None
    return (
        f"Cek {total} pertanyaan: {yes} ya ({YES_MARK}) · {no} tidak ({NO_MARK}) · "
        f"{unknown} tidak diketahui ({UNKNOWN_MARK})"
    )


def _check_number(check: Mapping[str, Any]) -> int:
    number = _int(check.get("number"))
    return 99 if number is None else number


def _risk_topic(code: str, evidence: Mapping[str, Any]) -> str:
    """The question's topic, with the number the design shows where the evidence has it."""
    if code == "support_break" and _dec(evidence.get("support_idr")) is not None:
        return f"support {_px(evidence['support_idr'])} tembus"
    if code == "beyond_noise" and _float(evidence.get("move_atr")) is not None:
        return f"gerak {_num(evidence['move_atr'])}{TIMES} ATR"
    if code == "selling_pressure" and _float(evidence.get("volume_ratio")) is not None:
        return f"volume jual {_num(evidence['volume_ratio'])}{TIMES}"
    if code == "position_impact" and _float(evidence.get("portfolio_share_pct")) is not None:
        share = _percent(evidence["portfolio_share_pct"], 0)
        return f"dampak besar ke posisi (porsi {share} dari modal portofolio)"
    return _text(RISK_CHECK_TEXT.get(code) or code or "?", 60)


def _risk_check(check: Mapping[str, Any]) -> str:
    code = str(check.get("code") or "")
    answer = check.get("answer")
    if answer not in ("yes", "no"):
        reason = RISK_UNKNOWN_TEXT.get(code) or RISK_CHECK_TEXT.get(code) or code or "?"
        return f"{UNKNOWN_MARK} {_text(reason, 60)}"
    mark = YES_MARK if answer == "yes" else NO_MARK
    return f"{mark} {_risk_topic(code, _section(check, 'evidence'))}"


def _checklist_lines(data: Mapping[str, Any], cap: int) -> list[str]:
    header = _answers_line(data)
    if header is None:
        return [f"Cek 10 pertanyaan: {UNAVAILABLE}"]
    checks = sorted(_mappings(data.get("checklist")), key=_check_number)
    marks = _capped([_risk_check(check) for check in checks], max(cap, 1))
    rows = [" · ".join(marks[i : i + CHECKS_PER_LINE]) for i in range(0, len(marks), CHECKS_PER_LINE)]
    return [header, *rows]


def _scenarios(data: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {str(item.get("name")): item for item in _mappings(data.get("scenarios"))}


def _scenario_line(name: str, scenario: Mapping[str, Any]) -> str:
    label = SCENARIO_TEXT[name]
    level = scenario.get("price_idr")
    share = scenario.get("pct_from_price")
    percent = f" ({_signed(share)})" if _float(share) is not None else ""
    if _dec(level) is None:
        line = f"• {label}: {UNKNOWN}"
    elif name == "recovery":
        line = f"• {label}: impas di {_px(level)}{percent}"
        r1 = _section(scenario, "source").get("r1_idr")
        if _dec(r1) is not None:
            line += f" · R1 {_px(r1)}"
    else:
        pnl = scenario.get("pnl_after_exit_idr")
        result = _rp(pnl, signed=True) if _dec(pnl) is not None else f"P/L {UNKNOWN}"
        line = f"• {label}: {_px(level)}{percent} · {result}"
        if name == "bearish":
            line += f" {BACK_ARROW} level evaluasi cut-loss"
    if scenario.get("note"):
        line += f" · {_text(scenario['note'])}"
    return line


def _scenario_lines(data: Mapping[str, Any]) -> list[str]:
    scenarios = _scenarios(data)
    if not scenarios.keys() & SCENARIO_TEXT.keys():
        return [f"Skenario: {UNAVAILABLE}"]
    unverified = "; tanpa support terverifikasi" if data.get("verified_support") is False else ""
    lines = [f"Skenario (harga · P/L setelah biaya keluar{unverified}):"]
    lines += [_scenario_line(name, scenarios[name]) for name in SCENARIO_TEXT if name in scenarios]
    if data.get("slippage_warning"):
        lines.append("⚠️ Posisi besar dibanding depth order book 1%: slippage bisa jauh lebih besar.")
    costs = _section(data, "assumptions")
    fee, tax, slippage = (_percent(_ratio_pct(costs, key), 2) for key in ("fee", "sell_tax", "slippage"))
    lines.append(
        f"Asumsi: fee {fee}, pajak {tax}, slippage {slippage}. "
        "Level bukan jaminan harga eksekusi; harga bisa melompat."
    )
    return lines


def _missing_text(item: str) -> str:
    return esc(MISSING_TEXT[item]) if item in MISSING_TEXT else _text(item)


def _insufficient_lines(data: Mapping[str, Any], cap: int) -> list[str]:
    previous = str(data.get("previous_level") or "").upper()
    before = f" (sebelumnya {_level_text(previous)})" if previous and previous != "INSUFFICIENT" else ""
    lines = [f"⚪ <b>PORTFOLIO RISK</b> · {_asset(data)} · BELUM CUKUP BUKTI{before}", _evaluated_line(data)]
    missing = [_missing_text(item) for item in _strings(data.get("insufficient"))]
    answers = _answers_line(data)
    _, _, unknown = _answer_counts(data)
    if missing:
        lines += ["Data yang kurang:", *_capped([f"• {item}" for item in missing], cap)]
    elif answers and unknown:
        lines.append(f"Data yang kurang: {unknown} pertanyaan tidak bisa dijawab")
    else:
        lines.append(f"Data yang kurang: {UNKNOWN}")
    if answers:
        lines.append(answers)
    return [*lines, "Tidak ada peringatan penurunan yang bisa disimpulkan dari data ini.", DISCLAIMER]


def _risk_lines(data: Mapping[str, Any], level: str, cap: int) -> list[str]:
    title = "PORTFOLIO RISK" if level == "NORMAL" else "PORTFOLIO RISK ALERT"
    change = _level_change(level, data.get("previous_level"))
    return [
        f"{LEVEL_ICON.get(level, '⚠️')} <b>{title}</b> · {_asset(data)} · {_level_text(level)}{change}",
        _evaluated_line(data),
        _position_line(data),
        _prices_line(_mappings(data.get("prices")), data.get("idx_vs_busd_pct"), with_price=False),
        _pnl_line(data),
        "",
        *_checklist_lines(data, cap),
        "",
        *_scenario_lines(data),
        "",
        "Yang perlu Anda putuskan: batas kerugian untuk posisi ini. Catat keputusan dengan "
        f"/catat {_command_asset(data)} ...",
        NOT_AN_ORDER,
        DISCLAIMER,
    ]


def _render_risk(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    """Template B from ``RiskAlertData``. Check evidence read: ``support_idr``, ``move_atr``,
    ``volume_ratio``, ``portfolio_share_pct``; scenario ``source.r1_idr``; ``assumptions``
    ``fee``/``sell_tax``/``slippage`` as ratios (``CostModel.as_dict``). Level INSUFFICIENT (or none) gives
    the "BELUM CUKUP BUKTI" variant."""
    level = _level(data)
    if level == "INSUFFICIENT":
        return _fitted(lambda cap: _insufficient_lines(data, cap))
    return _fitted(lambda cap: _risk_lines(data, level, cap))


def _lasting(data: Mapping[str, Any], produced_at: datetime | None) -> str:
    """`` sejak 08 Des 2026 14:20 WIB (1 hari 2 jam)`` from ``level_since``; empty when unknown."""
    since = _time(data.get("level_since"))
    if since is None:
        return ""
    text = f" sejak {format_wib(since, with_utc=False)}"
    if produced_at is not None:
        text += f" ({format_duration((produced_at - since).total_seconds())})"
    return text


def _render_reminder(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    """``risk_reminder`` (no blind holding): ``RiskAlertData`` plus ``level_since``, the ISO time the level
    started."""
    lines = [
        f"⏰ <b>{_asset(data)}</b> masih {_level_text(_level(data))}{_lasting(data, produced_at)} dan belum "
        f"ada catatan keputusan. Catat dengan /catat {_command_asset(data)} ...",
    ]
    bearish = _scenarios(data).get("bearish", {})
    if _dec(bearish.get("price_idr")) is not None:
        line = f"Level evaluasi cut-loss (Bearish): {_px(bearish['price_idr'])}"
        prices = _mappings(data.get("prices"))
        if prices:
            line += f" · harga {_price_ref(prices[0])}"
        lines.append(line)
    return [*lines, NOT_AN_ORDER, DISCLAIMER]


# --- template A -------------------------------------------------------------------------------------------


def _pattern_name(value: Any) -> str:
    """``pattern.bullish_engulfing`` → ``Bullish Engulfing``."""
    raw = str(value or "").removeprefix("pattern.")
    return _text(raw.replace("_", " ").title(), 60) if raw.strip() else UNKNOWN


def _zone(data: Mapping[str, Any]) -> str:
    """The watch zone, low and high price joined by an en dash."""
    low, high = data.get("watch_zone_low_idr"), data.get("watch_zone_high_idr")
    if _dec(low) is None and _dec(high) is None:
        return UNKNOWN
    return f"{_px(low)}{EN_DASH}{_px(high)}"


def _setup_line(setup: Mapping[str, Any]) -> str:
    line = f"Setup: {_pattern_name(setup.get('name'))}"
    location = LOCATION_TEXT.get(str(setup.get("location") or ""))
    if location:
        line += f" di {location}"
    version = _int(setup.get("detector_version"))
    if version is not None:
        line += f" (detektor v{version})"
    return line


def _check_item(check: Mapping[str, Any]) -> str:
    """The check's own ``text`` (with its value in it); without text, the code's label and ``value``."""
    text = " ".join(str(check.get("text") or "").split())
    if text:
        return _text(text, 80)
    code = str(check.get("code") or "")
    label = _text(OPPORTUNITY_CHECK_TEXT.get(code) or code or "?", 60)
    value = check.get("value")
    return f"{label} {_text(value, 30)}" if value not in (None, "") else label


def _evidence_lines(data: Mapping[str, Any], cap: int) -> list[str]:
    passed, known = _int(data.get("checks_passed")), _int(data.get("checks_known"))
    tally = f" ({passed}/{known})" if passed is not None and known is not None else ""
    groups: dict[bool | None, list[str]] = {True: [], False: [], None: []}
    for check in _mappings(data.get("checks")):
        state = check.get("passed")
        groups[state if isinstance(state, bool) else None].append(_check_item(check))
    marks = {True: YES_MARK, False: NO_MARK, None: UNKNOWN_MARK}
    rows = [
        _joined([f"{marks[state]} {item}" for item in items], cap, " · ")
        for state, items in groups.items()
        if items
    ]
    if not rows:
        return [f"Bukti{tally}: {UNAVAILABLE}"]
    return [f"Bukti{tally}: {rows[0]}", *(f"  {row}" for row in rows[1:])]


def _levels_line(data: Mapping[str, Any], cap: int) -> str:
    levels = [
        f"{_text(level.get('name') or level.get('label'), 10)} {_px(level.get('price_idr'))}"
        for level in _mappings(data.get("reference_levels"))
    ]
    return f"Level acuan: {_joined(levels, cap, ' · ')}" if levels else f"Level acuan: {UNAVAILABLE}"


def _costs_line(costs: Mapping[str, Any], break_even: Any) -> str:
    fee, tax, slippage, total = (
        _percent(_ratio_pct(costs, key), 2) for key in ("fee", "sell_tax", "slippage", "round_trip")
    )
    if fee == tax == slippage == total == UNKNOWN:
        return f"Biaya pulang-pergi (asumsi): {UNAVAILABLE} · impas {_px(break_even)}"
    return (
        f"Biaya pulang-pergi (asumsi): fee {fee} {TIMES} 2 + pajak jual {tax} + slippage {slippage} "
        f"{TIMES} 2 ≈ {total} · impas {_px(break_even)}"
    )


def _stats_line(stats: Any) -> str:
    """Out-of-sample statistics only when the claim rule passed (``passes_claim_rule``)."""
    if not isinstance(stats, Mapping) or stats.get("passes_claim_rule") is not True:
        return NO_EVIDENCE
    n = _int(stats.get("n_oos"))
    hit, low, high, mean = (
        _ratio_pct(stats, key) for key in ("hit_rate", "wilson_lo", "wilson_hi", "mean_net")
    )
    return (
        f"Statistik historis (out-of-sample): n={UNKNOWN if n is None else n} · untung bersih "
        f"{_percent(hit, 0)} (95%: {_num(low, 0)}{EN_DASH}{_percent(high, 0)}) · rata-rata bersih "
        f"{_signed(mean, 2)}"
    )


def _opportunity_lines(data: Mapping[str, Any], produced_at: datetime, cap: int) -> list[str]:
    timeframe = _text(data.get("timeframe"), 8)
    created = _time(data.get("created_at"))
    grade = str(data.get("grade") or "")
    return [
        f"📈 <b>MARKET OPPORTUNITY REPORT</b> · {_asset(data)} {timeframe}",
        f"Waktu: {_when(created)} · berlaku sampai {_clock(data.get('expires_at'), created or produced_at)}",
        _prices_line(_mappings(data.get("prices")), data.get("idx_vs_busd_pct"), with_price=True),
        "",
        _setup_line(_section(data, "setup")),
        *_evidence_lines(data, cap),
        f"Zona pantau: {_zone(data)}",
        f"Invalidasi tesis: close {timeframe} di bawah {_px(data.get('invalidation_idr'))}",
        _levels_line(data, cap),
        "",
        _costs_line(_section(data, "costs"), data.get("break_even_idr")),
        _stats_line(data.get("stats")),
        f"Kualitas bukti: {_text(grade, 2) if grade else UNKNOWN} (menilai bukti, bukan peluang profit)",
        f"⚠️ Jangan kejar bila harga sudah di atas {_px(data.get('chase_limit_idr'))}.",
        DISCLAIMER,
    ]


def _render_opportunity(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    """Template A from ``OpportunityData``. ``setup``: ``name`` (``pattern.<id>``), ``location``
    (support/resistance/neutral), ``detector_version``; ``reference_levels``: ``name``, ``price_idr``;
    ``costs``: ``fee``, ``sell_tax``, ``slippage``, ``round_trip`` as ratios (or ``<key>_pct``); ``stats``:
    ``passes_claim_rule``, ``n_oos``, ``hit_rate``, ``wilson_lo``, ``wilson_hi``, ``mean_net`` (ratios)."""
    return _fitted(lambda cap: _opportunity_lines(data, produced_at, cap))


# --- template D -------------------------------------------------------------------------------------------


def _source_names(data: Mapping[str, Any]) -> list[str]:
    return [
        _text(source.get("name") or source.get("publisher") or source.get("code"), 40)
        for source in _mappings(data.get("sources"))
    ]


def _news_time(data: Mapping[str, Any], reference: datetime | None) -> str:
    """Publication time, else the time the system saw the item."""
    return _clock(data.get("published_at") or data.get("first_seen_at"), reference)


def _affected(data: Mapping[str, Any], cap: int) -> str:
    assets = [_text(asset, 20) for asset in _strings(data.get("assets"))]
    exchanges = [_text(EXCHANGE_TEXT.get(name.lower(), name), 30) for name in _strings(data.get("exchanges"))]
    parts = assets + exchanges
    return _joined(parts, cap) if parts else UNKNOWN


def _verification_text(reason: Mapping[str, Any]) -> str:
    verification = str(reason.get("verification") or "")
    if verification == "official":
        return "sumber resmi"
    if verification == "confirmed":
        count = _int(reason.get("confirmations"))
        return f"{count} publisher independen" if count else "≥ 2 publisher independen"
    if verification == "unverified":
        return "belum terkonfirmasi"
    return f"verifikasi {UNKNOWN}"


def _impact_line(data: Mapping[str, Any]) -> str:
    impact = str(data.get("impact") or "")
    reason = _section(data, "reason")
    categories = [
        _text(CATEGORY_TEXT.get(code, code.replace("_", " ")), 40)
        for code in _strings(reason.get("categories"))
    ]
    line = (
        f"Kelas dampak: {_text(IMPACT_TEXT.get(impact, impact.replace('_', ' ')), 20)} · alasan: "
        f"{', '.join([*categories, _verification_text(reason)])}"
    )
    assessed = ASSESSED_TEXT.get(str(data.get("assessed_by") or ""))
    return f"{line} · dinilai {assessed}" if assessed else line


def _reaction_line(reaction: Any) -> str | None:
    """``BTC +2,1% (15 m) · volume 3,4x normal``; None without data. Keys: ``asset``, ``change_pct``,
    ``minutes``, ``volume_ratio``, ``moved_before``."""
    if not isinstance(reaction, Mapping) or _float(reaction.get("change_pct")) is None:
        return None
    line = f"{_text(reaction.get('asset'), 20)} {_signed(reaction['change_pct'])}"
    minutes = _int(reaction.get("minutes"))
    if minutes is not None:
        line += f" ({minutes} m)"
    if _float(reaction.get("volume_ratio")) is not None:
        line += f" · volume {_num(reaction['volume_ratio'])}{TIMES} normal"
    if reaction.get("moved_before") is True:
        line += " · harga bergerak sebelum berita"
    return line


def _related(data: Mapping[str, Any], cap: int) -> str:
    positions = [
        f"{_text(item.get('asset'), 20)} (modal {_rp(item.get('cost_basis_idr'))})"
        for item in _mappings(data.get("related_positions"))
    ]
    return _joined(positions, cap) if positions else "tidak ada"


def _news_lines(data: Mapping[str, Any], produced_at: datetime, cap: int, *, critical: bool) -> list[str]:
    title = "CRITICAL NEWS ALERT" if critical else "BERITA PENTING"
    if data.get("confirmed") is True:
        lines = [f"{'🚨' if critical else '📰'} <b>{title}</b> · TERKONFIRMASI"]
    else:
        lines = [f"⚠️ <b>{title}</b> · BELUM TERKONFIRMASI", "Jangan bertindak hanya berdasarkan berita ini."]
    names = _source_names(data)
    sources = _joined(names, min(cap, SOURCES_SHOWN), " + ") if names else UNKNOWN
    published = _clock(data.get("published_at"), produced_at)
    seen = _clock(data.get("first_seen_at"), produced_at)
    reaction = _reaction_line(data.get("reaction"))
    lines += [
        _text(data.get("title"), TITLE_LIMIT),
        f"Sumber: {sources} · terbit {published} · terlihat sistem {seen}",
        f"Terdampak: {_affected(data, cap)}",
        _impact_line(data),
        f"Reaksi harga sejak terbit: {reaction or 'belum ada data'}",
        f"Posisi Anda yang terkait: {_related(data, cap)}",
    ]
    if reaction:
        lines.append("Waktu berita dan gerak harga berdekatan; itu belum membuktikan sebab.")
    url = _url(data.get("url"))
    if url:
        lines.append(url)
    return [*lines, DISCLAIMER]


def _render_news_critical(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    """Template D from ``NewsAlertData``. ``sources``: ``name``; ``reason``: ``categories``, ``verification``
    (official/confirmed/unverified), ``confirmations``; ``reaction``: see ``_reaction_line``;
    ``related_positions``: ``asset``, ``cost_basis_idr``. Never says TERKONFIRMASI unless ``confirmed``."""
    return _fitted(lambda cap: _news_lines(data, produced_at, cap, critical=True))


def _render_news_important(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    """``news_important``: template D with the "BELUM TERKONFIRMASI" header (its digest line is in
    ``summary_lines``)."""
    return _fitted(lambda cap: _news_lines(data, produced_at, cap, critical=False))


# --- market move ------------------------------------------------------------------------------------------


def _timeframe_rank(member: Mapping[str, Any]) -> int:
    timeframe = str(member.get("timeframe") or "")
    return TIMEFRAME_ORDER.index(timeframe) if timeframe in TIMEFRAME_ORDER else len(TIMEFRAME_ORDER)


def _is_volume(member: Mapping[str, Any]) -> bool:
    return member.get("kind") == "volume_anomaly"


def _escalated(value: Any) -> str | None:
    """Previous level of an escalation: a severity name, or its rank (MODERATE 1, HIGH 2, EXTREME 3)."""
    if value is None or value == "":
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        names = {rank: name for name, rank in SEVERITY_RANK.items()}
        return names.get(value, str(value))
    return str(value)


def _member_escalation(member: Mapping[str, Any]) -> str:
    previous = _escalated(
        member.get("escalated_from") or _section(member, "confirmation").get("escalated_from")
    )
    return f" (naik dari {_text(previous, 20)})" if previous else ""


def _cross_check(confirmation: Mapping[str, Any]) -> str:
    cross = confirmation.get("cross_check")
    if not isinstance(cross, Mapping):
        return ""
    sources = _section(cross, "sources")
    divergent = _strings(cross.get("divergent"))
    if divergent:
        name = divergent[0]
        deviation = _float(_section(sources, name).get("deviation_bps"))
        gap = "" if deviation is None else f" {_signed(deviation / 100, 2)}"
        return f" · ⚠ divergen {_text(CROSS_CHECK_SOURCE.get(name, name), 20)}{gap}"
    return " · cek silang ✅" if sources else " · tanpa pembanding"


def _member_line(member: Mapping[str, Any], reference: datetime) -> str:
    metrics = _section(member, "metrics")
    timeframe = _text(member.get("timeframe"), 8)
    head = f"{_text(member.get('severity'), 10)}{_member_escalation(member)}"
    candle = f" · candle {_clock(member.get('candle_open_time'), reference)}"
    z = _float(metrics.get("z"))
    if _is_volume(member):
        ratio = metrics.get("ratio")
        volume = f"{_num(ratio)}{TIMES} median" if _float(ratio) is not None else "di atas median"
        spread = f" (z = {_num(z)})" if z is not None else ""
        return f"• Volume {timeframe} · {head}: {volume}{spread}{candle}"
    sigma = f" ({_num(abs(z))}{SIGMA})" if z is not None else ""
    before, after = _float(metrics.get("prev_close")), _float(metrics.get("close"))
    prices = f" · {_usdt(before)} {ARROW} {_usdt(after)}" if before is not None and after is not None else ""
    move = _signed(metrics.get("move_pct"), 2)
    cross = _cross_check(_section(member, "confirmation"))
    return f"• {timeframe} · {head}: {move}{sigma}{prices}{candle}{cross}"


def _sorted_members(data: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return sorted(_mappings(data.get("members")), key=lambda m: (_is_volume(m), _timeframe_rank(m)))


def _market_lines(data: Mapping[str, Any], produced_at: datetime, cap: int) -> list[str]:
    members = _sorted_members(data)
    severities = [str(m.get("severity") or "") for m in members]
    severity = max(severities, key=lambda s: SEVERITY_RANK.get(s, 0), default="")
    direction = DIRECTION_TEXT.get(str(data.get("direction") or ""))
    title = f"PERGERAKAN PASAR · {_asset(data)}" + (f" {direction.upper()}" if direction else "")
    level = f" · {_text(severity, 10)}" if severity else ""
    lines = [f"{SEVERITY_ICON.get(severity, '⚠️')} <b>{title}</b>{level}"]
    previous = _escalated(data.get("escalated_from"))
    if previous:
        lines.append(f"<b>UPDATE:</b> naik dari {_text(previous, 20)}")
    if data.get("held") is True:
        lines.append("📌 Aset ini ada di portofolio Anda.")
    metrics = _section(members[0], "metrics") if members else {}
    if metrics.get("pair"):
        exchange = f" ({_text(str(metrics['exchange']).capitalize(), 20)})" if metrics.get("exchange") else ""
        lines.append(f"Pasar: {_text(metrics['pair'], 20)}{exchange}")
    rows = [_member_line(member, produced_at) for member in members]
    lines += _capped(rows, cap) if rows else [f"Rincian pergerakan: {UNAVAILABLE}"]
    return [*lines, DISCLAIMER]


def _render_market_move(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    """``market_move`` from ``MarketMoveData``; optional ``escalated_from`` (severity or rank). Members are
    the market alerts of one asset and direction: ``kind`` (price_movement/volume_anomaly), ``timeframe``,
    ``candle_open_time``, ``severity``, ``escalated_from``, ``metrics`` (``pair``, ``exchange``,
    ``move_pct``, ``z``, ``prev_close``, ``close``, ``ratio``) and ``confirmation.cross_check`` as in the
    legacy alert data."""
    return _fitted(lambda cap: _market_lines(data, produced_at, cap))


# --- report C ---------------------------------------------------------------------------------------------


def _incomplete_text(item: Mapping[str, Any]) -> str:
    count = _int(item.get("count"))
    waiting = INCOMPLETE_TEXT.get(str(item.get("reason") or ""), "belum lengkap")
    amount = f"{count} transaksi " if count is not None else ""
    return f"{_text(item.get('asset'), 20)}: {amount}{waiting}"


def _totals_lines(data: Mapping[str, Any], cap: int) -> list[str]:
    totals = _section(data, "totals")
    positions = _mappings(data.get("assets"))
    cost = totals.get("open_cost_idr")
    if not positions:
        value = f"Modal terbuka {_rp(cost) if _dec(cost) is not None else 'Rp0'} · belum ada posisi terbuka"
    else:
        ref = totals.get("value_ref")
        partial = " untuk aset yang lengkap" if totals.get("value_partial") is True else ""
        worth = (
            f"nilai{f' ({_text(ref, 12)})' if ref else ''} {_rp(totals['value_idr'])}{partial}"
            if _dec(totals.get("value_idr")) is not None
            else "nilai belum bisa dihitung"
        )
        share = totals.get("unrealized_pct")
        percent = f" ({_signed(share)})" if _float(share) is not None else ""
        value = (
            f"Modal terbuka {_rp(cost)} · {worth} · belum terealisasi "
            f"{_rp(totals.get('unrealized_idr'), signed=True)}{percent}"
        )
    if "incomplete" not in totals:
        state = UNKNOWN
    else:
        gaps = [_incomplete_text(item) for item in _mappings(totals.get("incomplete"))]
        state = f"belum lengkap ({_joined(gaps, cap, '; ')})" if gaps else "lengkap"
    total, day = totals.get("realized_idr"), totals.get("realized_24h_idr")
    overall = f"{_rp(total, signed=True)} total" if _dec(total) is not None else f"total {UNKNOWN}"
    recent = f"{_rp(day, signed=True)} dalam 24 jam" if _dec(day) is not None else f"dalam 24 jam {UNKNOWN}"
    return [value, f"Terealisasi: {overall} · {recent}", f"Data: {state}"]


def _asset_part(item: Mapping[str, Any]) -> str:
    if _float(item.get("unrealized_pct")) is not None:
        value = _signed(item["unrealized_pct"])
    elif _dec(item.get("value_idr")) is not None:
        value = f"nilai {_rp(item['value_idr'])}"
    else:
        value = "nilai belum bisa dihitung"
    level = str(item.get("risk_level") or "").upper()
    risk = _level_text(level) if level else "risiko belum dinilai"
    return f"{_text(item.get('asset'), 20)} {value} · {risk}"


def _fear_greed_text(fear_greed: Any) -> str:
    if not isinstance(fear_greed, Mapping) or _int(fear_greed.get("value")) is None:
        return f"Fear &amp; Greed {UNAVAILABLE}"
    value, before = _int(fear_greed.get("value")), _int(fear_greed.get("value_7d"))
    text = f"Fear &amp; Greed {value}"
    if before is not None and value is not None:
        change = "naik dari" if value > before else "turun dari" if value < before else "sama dengan"
        text += f" ({change} {before})"
    return text


def _market_line(market: Mapping[str, Any]) -> str:
    if not market:
        return f"Pasar 24 jam: {UNAVAILABLE}"
    rate = market.get("usdt_idr")
    jisdor = market.get("jisdor_idr")
    rate_text = _num(rate, 0) if _float(rate) is not None else UNKNOWN
    jisdor_text = _num(jisdor, 0) if _float(jisdor) is not None else UNAVAILABLE
    return (
        f"Pasar 24 jam: BTC {_signed(market.get('btc_24h_pct'))} · USDT/IDR {rate_text} "
        f"(JISDOR {jisdor_text}) · {_fear_greed_text(market.get('fear_greed'))}"
    )


def _count_text(value: Any) -> str:
    count = _int(value)
    return UNAVAILABLE if count is None else str(count)


def _news_count_line(news: Mapping[str, Any]) -> str:
    confirmed = _int(news.get("confirmed_24h"))
    if confirmed is None:
        return f"Berita terkonfirmasi: {UNAVAILABLE}"
    touching = _int(news.get("touching_user_24h"))
    return f"Berita terkonfirmasi: {confirmed}" + (f" ({touching} menyangkut aset Anda)" if touching else "")


def _report_lines(data: Mapping[str, Any], produced_at: datetime, cap: int) -> list[str]:
    generated = (_time(data.get("generated_at")) or produced_at).astimezone(WIB)
    signals = _section(data, "light_signals_24h")
    positions = _mappings(data.get("assets"))
    lines = [
        f"📊 <b>DAILY PORTFOLIO REPORT</b> · {WEEKDAYS[generated.weekday()]}, {format_date_wib(generated)} "
        f"{generated:%H:%M} WIB",
        *_totals_lines(data, cap),
        "",
    ]
    if positions:
        lines.append(f"Per aset: {_joined([_asset_part(item) for item in positions], cap, ' | ')}")
    lines += [
        _market_line(_section(data, "market")),
        _news_count_line(_section(data, "news")),
        f"Setup teknikal belum tervalidasi (info saja): {_count_text(data.get('setups_unvalidated_24h'))}",
        f"Sinyal ringan 24 jam: anomali volume {_count_text(signals.get('volume_anomaly'))} · "
        f"lonjakan mention komunitas {_count_text(signals.get('community_spike'))}",
    ]
    paper = _section(data, "paper_7d")
    trades = _int(paper.get("trades"))
    if trades:
        lines.append(
            f"Paper trading 7 hari: {trades} trade · rata-rata bersih {_signed(paper.get('mean_net_pct'))}"
        )
    return [*lines, "", esc(REFERENCES_NOTE)]


def _render_portfolio_report(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    """Report C from ``PortfolioReportData``. ``totals``: ``open_cost_idr``, ``value_idr``, ``value_ref``,
    ``value_partial``, ``unrealized_idr``, ``unrealized_pct``, ``realized_idr``, ``realized_24h_idr``,
    ``incomplete`` [{``asset``, ``count``, ``reason`` quantity/cash/price}]; ``assets``: [{``asset``,
    ``value_idr``, ``unrealized_pct``, ``risk_level``}]; ``market``: ``btc_24h_pct``, ``usdt_idr``,
    ``jisdor_idr``, ``fear_greed`` {``value``, ``value_7d``}; ``news``: ``confirmed_24h``,
    ``touching_user_24h``; ``light_signals_24h``: ``volume_anomaly``, ``community_spike``; ``paper_7d``:
    ``trades``, ``mean_net_pct`` (line shown only with trades)."""
    return _fitted(lambda cap: _report_lines(data, produced_at, cap))


# --- summaries, digest, P1 catch-up -----------------------------------------------------------------------


def _risk_summary(data: Mapping[str, Any], reference: datetime | None) -> list[str]:
    asset = _asset(data)
    level = _level(data)
    command = f"/detail {_command_asset(data)}"
    if level == "INSUFFICIENT":
        missing = len(_strings(data.get("insufficient")))
        gaps = f" · {missing} data kurang" if missing else ""
        return [f"{asset} BELUM CUKUP BUKTI{gaps} · {command}"]
    yes, _, unknown = _answer_counts(data)
    change = _level_change(level, data.get("previous_level"))
    lines = [f"{asset} {_level_text(level)}{change} · {yes} ya · {unknown} tidak diketahui · {command}"]
    details = []
    prices = _mappings(data.get("prices"))
    if prices:
        details.append(f"harga {_price_ref(prices[0])}")
    bearish = _scenarios(data).get("bearish", {})
    if _dec(bearish.get("price_idr")) is not None:
        details.append(f"Bearish {_px(bearish['price_idr'])} {BACK_ARROW} level evaluasi cut-loss")
    return lines + ([" · ".join(details)] if details else [])


def _reminder_summary(data: Mapping[str, Any], reference: datetime | None) -> list[str]:
    return [
        f"⏰ {_asset(data)} masih {_level_text(_level(data))}{_lasting(data, reference)}, belum ada catatan "
        f"keputusan · /catat {_command_asset(data)} ..."
    ]


def _opportunity_summary(data: Mapping[str, Any], reference: datetime | None) -> list[str]:
    timeframe = _text(data.get("timeframe"), 8)
    grade = str(data.get("grade") or "")
    until = _clock(data.get("expires_at"), reference or _time(data.get("created_at")))
    invalidation = _px(data.get("invalidation_idr"))
    return [
        f"{_asset(data)} {timeframe} {_pattern_name(_section(data, 'setup').get('name'))} · grade "
        f"{_text(grade, 2) if grade else UNKNOWN} · berlaku s/d {until}",
        f"Zona pantau {_zone(data)} · invalidasi: close {timeframe} di bawah {invalidation} · "
        f"jangan kejar di atas {_px(data.get('chase_limit_idr'))}",
    ]


def _news_summary(data: Mapping[str, Any], reference: datetime | None) -> list[str]:
    label = "🚨 TERKONFIRMASI" if data.get("confirmed") is True else UNCONFIRMED_LINE
    names = _source_names(data)
    source = names[0] if names else UNKNOWN
    impact = str(data.get("impact") or "")
    return [
        f"{label}: {_text(data.get('title'))} ({source}, {_news_time(data, reference)})",
        f"Terdampak: {_affected(data, 5)} · kelas dampak "
        f"{_text(IMPACT_TEXT.get(impact, impact.replace('_', ' ')), 20)}",
    ]


def _move_summary(data: Mapping[str, Any], reference: datetime | None) -> list[str]:
    parts = []
    for member in _sorted_members(data):
        metrics = _section(member, "metrics")
        timeframe = _text(member.get("timeframe"), 8)
        z = _float(metrics.get("z"))
        if _is_volume(member):
            ratio = metrics.get("ratio")
            parts.append(f"volume {timeframe} {_num(ratio)}{TIMES}" if _float(ratio) is not None else "")
        else:
            sigma = f" ({_num(abs(z))}{SIGMA})" if z is not None else ""
            parts.append(f"{timeframe} {_signed(metrics.get('move_pct'))}{sigma}")
    moves = " · ".join(part for part in parts if part) or f"pergerakan {UNKNOWN}"
    held = " · aset dipegang" if data.get("held") is True else ""
    return [f"{_asset(data)} {moves}{held}"]


def _report_summary(data: Mapping[str, Any], reference: datetime | None) -> list[str]:
    totals = _section(data, "totals")
    return [
        f"Laporan portofolio harian · modal terbuka {_rp(totals.get('open_cost_idr'))} · belum terealisasi "
        f"{_rp(totals.get('unrealized_idr'), signed=True)}"
    ]


_SUMMARIES: dict[NotificationKind, Summary] = {
    NotificationKind.RISK_LEVEL_CHANGED: _risk_summary,
    NotificationKind.RISK_REMINDER: _reminder_summary,
    NotificationKind.OPPORTUNITY_REPORT: _opportunity_summary,
    NotificationKind.NEWS_CRITICAL: _news_summary,
    NotificationKind.NEWS_IMPORTANT: _news_summary,
    NotificationKind.MARKET_MOVE: _move_summary,
    NotificationKind.REPORT_PORTFOLIO_DAILY: _report_summary,
}


def _summary(kind: str, data: Mapping[str, Any], reference: datetime | None) -> list[str]:
    try:
        summarize = _SUMMARIES.get(NotificationKind(kind))
    except ValueError:
        summarize = None
    if summarize is None:
        asset = f" · {_asset(data)}" if data.get("asset") else ""
        return [f"{_kind_text(kind) if kind else 'item'}{asset}"]
    return summarize(data, reference)


def summary_lines(kind: NotificationKind, data: Mapping[str, Any]) -> list[str]:
    """Lines for one held item inside the digest or the P1 catch-up: a one-line summary first, then details.

    The lines carry no bullet; the container puts "• " before the first and indents the others. Times are
    shown without a day; the containers pass their own time to show the day of items from another day.
    """
    return _summary(str(kind), data, None)


def _entry(entry: Mapping[str, Any]) -> tuple[str, Mapping[str, Any]]:
    """An item of ``DigestData.full``/``short`` or of the catch-up: ``kind``, ``data``, ``requested_at``."""
    data = entry.get("data")
    return str(entry.get("kind") or ""), data if isinstance(data, Mapping) else entry


# Digest sections in order; kinds without a section go to "Lainnya".
DIGEST_SECTIONS: dict[str, frozenset[NotificationKind]] = {
    "risk": frozenset({NotificationKind.RISK_LEVEL_CHANGED, NotificationKind.RISK_REMINDER}),
    "opportunity": frozenset({NotificationKind.OPPORTUNITY_REPORT}),
    "news": frozenset({NotificationKind.NEWS_IMPORTANT, NotificationKind.NEWS_CRITICAL}),
    "market": frozenset({NotificationKind.MARKET_MOVE}),
}
DIGEST_TITLES = {
    "risk": "<b>Risiko</b>",
    "opportunity": "<b>Peluang</b> (bukti A/B)",
    "news": "<b>Berita</b>",
    "market": "<b>Pergerakan aset yang tidak dipegang</b>",
    "other": "<b>Lainnya</b>",
}


def _digest_section(kind: str) -> str:
    return next((name for name, kinds in DIGEST_SECTIONS.items() if kind in kinds), "other")


def _digest_lines(data: Mapping[str, Any], produced_at: datetime, cap: int) -> list[str]:
    tick = _time(data.get("until")) or produced_at
    entries = [(entry, True) for entry in _mappings(data.get("full"))]
    entries += [(entry, False) for entry in _mappings(data.get("short"))]
    total = len(entries) + max(_int(data.get("remaining")) or 0, 0)
    shown = entries[:cap]
    sections: dict[str, list[str]] = {}
    titles = dict(DIGEST_TITLES)
    for entry, full in shown:
        kind, item = _entry(entry)
        summary = _summary(kind, item, tick)
        section = _digest_section(kind)
        if section == "market" and item.get("held") is True:
            titles["market"] = "<b>Pergerakan pasar</b>"
        rows = [f"• {summary[0]}", *(f"  {line}" for line in summary[1:])] if full else [f"• {summary[0]}"]
        sections.setdefault(section, []).extend(rows)
    lines = [f"🗂 <b>DIGEST</b> · {tick.astimezone(WIB):%H:%M} WIB · {total} item (tanpa suara)"]
    for section, title in titles.items():
        if section in sections:
            lines += [title, *sections[section]]
    hidden = total - len(shown)
    if hidden:
        lines.append(f"… dan {hidden} item lain (ringkasan di laporan harian)")
    elif not shown:
        lines.append("Tidak ada item.")
    return [*lines, DISCLAIMER]


def _render_digest(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    """``digest`` from ``DigestData``: ``until`` is the digest tick; ``full`` items show every summary line,
    ``short`` items the first; ``remaining`` items are only counted. Items: ``kind``, ``data``,
    ``requested_at``."""
    return _fitted(lambda cap: _digest_lines(data, produced_at, cap))


def _catchup_lines(data: Mapping[str, Any], produced_at: datetime, cap: int) -> list[str]:
    items = _mappings(data.get("items"))
    total = len(items) + max(_int(data.get("remaining")) or 0, 0)
    limit = _int(data.get("max_per_hour"))
    reason = f"batas {limit}/jam" if limit else "batas pesan per jam"
    lines = [f"⏳ <b>PESAN P1 TERTUNDA</b> · {total} pesan ditahan karena {reason}"]
    for entry in items[:cap]:
        kind, item = _entry(entry)
        first = _summary(kind, item, produced_at)[0]
        moment = _clock(entry.get("requested_at"), produced_at)
        lines.append(f"• {first}" if moment == UNKNOWN else f"• {moment} · {first}")
    hidden = total - len(items[:cap])
    if hidden:
        lines.append(f"… dan {hidden} pesan lain")
    elif not items:
        lines.append("Tidak ada pesan tertunda.")
    return [*lines, DISCLAIMER]


def _render_catchup(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    """``p1_catchup``: ``items`` (``kind``, ``data``, ``requested_at``), ``remaining`` (not listed),
    ``max_per_hour`` (``NOTIFY_P1_MAX_PER_HOUR``)."""
    return _fitted(lambda cap: _catchup_lines(data, produced_at, cap))


# --- /contoh, /watchlist ----------------------------------------------------------------------------------


def _sample_counts(data: Mapping[str, Any], period: str, cap: int) -> list[str]:
    counts = _section(data, "counts")
    order = {kind.value: index for index, kind in enumerate(KIND_TEXT)}
    rows = sorted(counts.items(), key=lambda row: (order.get(str(row[0]), len(order)), str(row[0])))
    lines = [
        f"🧪 <b>CONTOH PESAN SHADOW</b> · {period}",
        "Jenis pesan baru disimpan sebagai contoh dan belum dikirim otomatis.",
    ]
    if rows:
        lines += _capped([f"• {_kind_text(str(kind))}: {_count_text(count)}" for kind, count in rows], cap)
    else:
        lines.append(f"Belum ada contoh dalam {period}.")
    sample = _section(data, "sample")
    if _time(sample.get("requested_at")) is not None:
        kind = _kind_text(str(sample.get("kind") or ""))
        lines.append(f"Contoh terbaru: {kind} · {_when(sample['requested_at'])}")
    return [*lines, SAMPLE_CHOICES]


def _sample_lines(head: str, text: str) -> list[str]:
    """The stored message under the header; trailing lines are dropped when it does not fit."""
    body = text.split("\n")
    marker = "<i>… (contoh dipotong)</i>"
    if len("\n".join([head, "", *body])) <= MAX_MESSAGE_LENGTH:
        return [head, "", *body]
    while body and len("\n".join([head, "", *body, marker])) > MAX_MESSAGE_LENGTH:
        body.pop()
    return [head, "", *body, marker]


def _render_samples(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    """``/contoh`` from ``SamplesReplyData``. ``counts``: kind value → number of shadow messages; ``sample``:
    ``kind``, ``requested_at`` and ``text``. ``text`` is a stored message rendered by these templates (HTML,
    every value already escaped) and is inserted unchanged; without an alias only its kind and time are shown.
    """
    days = _int(data.get("days"))
    period = f"{days} hari terakhir" if days else "beberapa hari terakhir"
    alias = data.get("alias")
    if alias is None or not str(alias).strip():
        return _fitted(lambda cap: _sample_counts(data, period, cap))
    name = str(alias).strip().lower()
    if name not in SAMPLE_ALIASES:
        return [f"Jenis <code>{_text(alias, 30)}</code> belum dikenal.", SAMPLE_CHOICES]
    sample = _section(data, "sample")
    text = str(sample.get("text") or "")
    if not text.strip():
        return [f"🧪 Belum ada contoh {name} dalam {period}.", SAMPLE_CHOICES]
    head = f"🧪 <b>CONTOH (tidak dikirim otomatis)</b> · {name}"
    if _time(sample.get("requested_at")) is not None:
        head += f" · {_when(sample['requested_at'])}"
    return _sample_lines(head, text)


def _universe_rank(entry: Mapping[str, Any]) -> int:
    rank = _int(entry.get("rank"))
    return 1_000_000 if rank is None else rank


def _watchlist_lines(data: Mapping[str, Any], produced_at: datetime, cap: int) -> list[str]:
    entries = _mappings(data.get("entries"))
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for entry in entries:
        groups.setdefault(str(entry.get("source") or ""), []).append(entry)
    lines = [
        f"👀 <b>WATCHLIST</b> · {len(entries)} aset dipantau · {format_wib(produced_at, with_utc=False)}"
    ]
    labels = dict(WATCH_SOURCES)
    for source in [*labels, *sorted(set(groups) - set(labels))]:
        group = groups.get(source)
        if not group:
            continue
        label = labels.get(source, "Lainnya")
        if source == "universe":
            group = sorted(group, key=_universe_rank)
            label = "Universe (volume 24 jam teratas)"
        names = [_text(entry.get("asset"), 20) for entry in group]
        lines.append(f"{label}: {_joined(names, cap)}")
    if not entries:
        lines.append("Belum ada aset yang dipantau.")
    return [*lines, WATCHLIST_USAGE]


def _render_watchlist(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    """``/watchlist`` from ``WatchlistReplyData``. ``entries``: active rows with ``asset``, ``source``
    (user/holding/seed/universe) and ``rank`` (universe); ``reason`` of a problem: see
    ``WATCHLIST_PROBLEM_TEXT``."""
    action = str(data.get("action") or "list")
    asset = _command_asset(data)
    if action == "added":
        return [
            f"✅ {asset} ditambahkan ke watchlist (entri pengguna). Pemantauan dimulai setelah watchlist "
            "dimuat ulang (≤ 1 menit)."
        ]
    if action == "confirm_remove":
        return [
            f"🗑️ Hapus {asset} dari watchlist pengguna?",
            "Tekan ✅ Ya, hapus dalam 10 menit. Sebelum itu tidak ada yang berubah.",
        ]
    if action == "removed":
        return [f"🗑️ {asset} dihapus dari watchlist pengguna."]
    if action == "problem":
        template = WATCHLIST_PROBLEM_TEXT.get(str(data.get("reason") or ""))
        problem = template.format(asset=asset) if template else "Perintah watchlist tidak bisa diproses."
        return [problem, WATCHLIST_USAGE]
    return _fitted(lambda cap: _watchlist_lines(data, produced_at, cap))


# --- /detail ----------------------------------------------------------------------------------------------


def _detail_risk(risk: Mapping[str, Any] | None) -> str:
    if not risk:
        return "Risiko: belum dinilai"
    level = _level(risk)
    evaluated = f"dinilai {_when(risk.get('evaluated_at'))}"
    if level == "INSUFFICIENT":
        missing = [_missing_text(item) for item in _strings(risk.get("insufficient"))]
        gaps = f" · data kurang: {_joined(missing, 3, '; ')}" if missing else ""
        return f"Risiko: BELUM CUKUP BUKTI · {evaluated}{gaps}"
    yes, no, unknown = _answer_counts(risk)
    since = _when(risk.get("level_since"))
    moment = evaluated if since == UNKNOWN else f"sejak {since}"
    version = _int(risk.get("rules_version"))
    rules = f" (risk_rules v{version})" if version is not None else ""
    return f"Risiko: {_level_text(level)} {moment} · {yes} ya · {no} tidak · {unknown} tidak diketahui{rules}"


def _detail_scenarios(risk: Mapping[str, Any] | None) -> str:
    scenarios = _scenarios(risk) if risk else {}
    parts = []
    for name in ("normal", "bearish", "severe"):
        if name in scenarios:
            mark = f" {BACK_ARROW} cut-loss" if name == "bearish" else ""
            parts.append(f"{SCENARIO_TEXT[name]} {_px(scenarios[name].get('price_idr'))}{mark}")
    if "recovery" in scenarios:
        parts.append(f"impas {_px(scenarios['recovery'].get('price_idr'))}")
    if not parts:
        return f"Skenario: {UNAVAILABLE}"
    unverified = " · tanpa support terverifikasi" if risk and risk.get("verified_support") is False else ""
    return "Skenario: " + " · ".join(parts) + unverified


def _detail_technical(technical: Mapping[str, Any] | None) -> str:
    if not technical:
        return f"Teknikal: {UNAVAILABLE}"
    trends = _section(technical, "trends")
    trend = " · ".join(
        f"{timeframe} {TREND_TEXT.get(str(trends.get(timeframe)), UNKNOWN)}"
        for timeframe in ("15m", "1h", "4h")
    )
    distance = technical.get("s1_atr")
    s1 = f"S1 {_px(technical.get('s1_idr'))}"
    if _dec(technical.get("s1_idr")) is not None and _float(distance) is not None:
        s1 += f" ({_num(distance)} ATR)"
    return (
        f"Teknikal: tren {trend} · {s1} · R1 {_px(technical.get('r1_idr'))} · "
        f"RSI 1h {_num(technical.get('rsi_1h'))} · ATR% 1h {_num(technical.get('atr_pct_1h'), 2)}"
    )


def _detail_news(news: Sequence[Mapping[str, Any]]) -> str:
    if not news:
        return "Berita terkonfirmasi 24 jam: 0"
    return f"Berita terkonfirmasi 24 jam: {len(news)} · {_text(news[0].get('title'), TITLE_LIMIT)}"


def detail_sections(context: DetailContext) -> list[str]:
    """Lines of ``/detail <ASET>`` after the position, value and transaction lines (SPEC §B.6), without a
    leading blank line. ``risk`` as in template B, plus the optional ``level_since``; ``technical``:
    ``trends`` (``15m``/``1h``/``4h`` → up/down/flat), ``s1_idr``, ``s1_atr``, ``r1_idr``, ``rsi_1h``,
    ``atr_pct_1h``; ``news``: confirmed items of the last 24 hours, newest first, with ``title``."""
    risk = context.get("risk")
    technical = context.get("technical")
    return [
        _detail_risk(risk),
        _detail_scenarios(risk),
        _detail_technical(technical),
        _detail_news(_mappings(context.get("news"))),
        DISCLAIMER,
    ]


ANALYSIS_RENDERERS: dict[NotificationKind, Renderer] = {
    NotificationKind.DIGEST: _render_digest,
    NotificationKind.P1_CATCHUP: _render_catchup,
    NotificationKind.REPORT_PORTFOLIO_DAILY: _render_portfolio_report,
    NotificationKind.REPLY_SAMPLES: _render_samples,
    NotificationKind.MARKET_MOVE: _render_market_move,
    NotificationKind.RISK_LEVEL_CHANGED: _render_risk,
    NotificationKind.RISK_REMINDER: _render_reminder,
    NotificationKind.OPPORTUNITY_REPORT: _render_opportunity,
    NotificationKind.NEWS_CRITICAL: _render_news_critical,
    NotificationKind.NEWS_IMPORTANT: _render_news_important,
    NotificationKind.REPLY_WATCHLIST: _render_watchlist,
}
# Recorded as notifications.template_version; raise a kind's number when its wording or layout changes.
TEMPLATE_VERSIONS: dict[NotificationKind, int] = dict.fromkeys(ANALYSIS_RENDERERS, 1)
