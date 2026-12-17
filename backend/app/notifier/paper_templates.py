"""Paper-trading messages for Telegram (docs/paper-trading/BLUEPRINT.md §11). Virtual money only.

The data comes from the paper engine's notices (app/paper/engine.py: started, trade, incident, closed) and
from app/paper/report.py (the daily and weekly reports and the /paper reply). Every message carries
"SIMULASI, bukan uang sungguhan". Rupiah, prices, quantities and percentages use the portfolio helpers
(``idr``, ``price``, ``qty``, ``pct``), times are shown in WIB, and every value goes through ``esc``.

Lists end with "… dan N lainnya": a renderer shortens its lists until the message fits Telegram's 4096
characters, so ``fit_lines`` in templates.py does not have to cut whole lines.

The daily report shows the S6/S7 observations next to the market briefing: Fear & Greed, Bluesky mentions,
verified news and the main risks of the account ``utama``. A part that report.py could not fill (None) gets
one short "belum tersedia" line.

The text helpers (``reason_text``, ``trend_text`` and the others) return plain text. app/paper/report.py uses
them for the Markdown of the final report too.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from app.core.timefmt import WIB, format_date_wib, format_duration, format_wib
from app.notifier.messages import NotificationKind
from app.notifier.portfolio_templates import ARROW, MINUS, TIMES, esc, idr, pct, price, qty
from app.notifier.telegram import MAX_MESSAGE_LENGTH

SIMULATION_LABEL = "SIMULASI, bukan uang sungguhan"
LABEL_LINE = f"🧪 <i>{SIMULATION_LABEL}</i>"
EN_DASH = "–"  # noqa: RUF001 - typographic en dash on purpose, for ranges of percentages
# RunConfig.late_after_s: a decision processed later than this after its decision time is late (BLUEPRINT §5).
LATE_AFTER_S = 900.0
# Entries per list, longest first; a renderer takes the first that keeps the message within Telegram's limit.
LIST_CAPS = (10, 5, 3, 1, 0)
PATTERNS_PER_ASSET = 3
UNKNOWN = "-"
TIMEFRAME_ORDER = ("1d", "4h", "1h", "15m", "5m")

ACTION_TEXT = {"hold": "tahan", "enter": "masuk", "exit": "keluar", "skip": "dilewati"}
SIDE_TEXT = {"buy": "BELI", "sell": "JUAL"}
TREND_TEXT = {"up": "naik", "down": "turun", "neutral": "netral"}
MTF_TEXT = {
    "aligned_up": "semua timeframe naik",
    "aligned_down": "semua timeframe turun",
    "bounce_in_downtrend": "pantulan jangka pendek dalam tren turun",
    "pullback_in_uptrend": "koreksi jangka pendek dalam tren naik",
    "higher_timeframes_disagree": "1d dan 4h berbeda arah",
    "unclear": "arah campuran",
}
STRUCTURE_TEXT = {
    "HH_HL": "HH/HL (naik)",
    "LH_LL": "LH/LL (turun)",
    "mixed": "campuran",
    "insufficient": "swing belum cukup",
}
PATTERN_TEXT = {
    "doji": "doji",
    "hammer": "hammer",
    "shooting_star": "shooting star",
    "engulfing": "engulfing",
    "morning_star": "morning star",
    "evening_star": "evening star",
    "pin_bar": "pin bar",
}
DIRECTION_TEXT = {"bullish": "naik", "bearish": "turun", "neutral": "netral"}
RUN_STATUS_TEXT = {
    "draft": "draf",
    "frozen": "dibekukan, menunggu T0",
    "running": "berjalan",
    "closed": "selesai",
    "aborted": "dihentikan",
}
# risk_overlay_v1 (BLUEPRINT §6).
RULE_TEXT = {"X1": "X1 tren patah", "X2": "X2 pengaman", "N": "N masuk lagi"}
RULE_DETAIL = {
    "X1": "tren 1d dan 4h turun, close 4h di bawah swing low terakhir, histogram MACD 4h negatif",
    "X2": f"close 4h ≤ close 4h tertinggi sejak masuk {MINUS} 3{TIMES}ATR14 4h, tren 4h turun",
    "N": "tren 1d tidak turun, tren 4h naik, close 4h di atas swing high terakhir, histogram MACD 4h "
    "positif, volume 4h ≥ median 20 candle",
}
CONDITION_TEXT = {
    "trend_1d_down": "tren 1d turun",
    "trend_4h_down": "tren 4h turun",
    "close_below_swing_low": "close 4h di bawah swing low",
    "macd_hist_negative": "histogram MACD 4h negatif",
    "below_peak_minus_atr": f"close 4h ≤ puncak {MINUS} 3{TIMES}ATR",
    "trend_1d_not_down": "tren 1d tidak turun",
    "trend_4h_up": "tren 4h naik",
    "close_above_swing_high": "close 4h di atas swing high",
    "macd_hist_positive": "histogram MACD 4h positif",
    "volume_confirmed": "volume 4h ≥ median 20 candle",
}
BLOCK_TEXT = {
    "min_hold": "belum 24 jam sejak masuk",
    "cooldown": "belum 24 jam sejak keluar",
    "entry_limit": "sudah 1 kali masuk dalam 24 jam",
}
REASON_TEXT = {
    "initial_allocation": "pembelian awal saat T0",
    "hold": "tahan posisi",
    "wait": "tunggu di kas",
    "superseded": "sistem terlambat, hanya jadwal terbaru yang diputuskan",
    "fill_pending": "fill sebelumnya belum selesai",
    "data_missing": "data belum lengkap",
}
CANCEL_TEXT = {
    "no_price": "tidak ada candle 1m aset atau USDT/IDR untuk menit fill dalam batas waktu",
    "nothing_to_buy": "kantong tidak punya kas untuk dibeli atau sudah memegang aset",
    "nothing_to_sell": "kantong tidak memegang aset untuk dijual",
}
EXIT_HORIZONS = (("24h", "24 jam"), ("72h", "72 jam"), ("7d", "7 hari"), ("end", "akhir"))
# S6/S7 observations in the daily report (SPEC §B.1, §B.2; CONTRACTS-S6S7 §1, §3).
NEWS_ITEMS_SHOWN = 3
NEWS_SOURCES_SHOWN = 3
IMPACT_TEXT = {
    "VERY_NEGATIVE": "sangat negatif",
    "NEGATIVE": "negatif",
    "NEUTRAL": "netral",
    "POSITIVE": "positif",
    "VERY_POSITIVE": "sangat positif",
    "UNCERTAIN": "belum pasti",
}
FNG_SOURCE_TEXT = {"alternative.me": "Alternative.me"}
RISK_TEXT = {
    "extreme_conditions": "Kondisi pasar ekstrem",
    "news_negative": "Berita negatif",
    "drawdown_excess": "Drawdown utama melebihi bh_ew5",
    "liquidity": "Likuiditas",
    "concentration": "Konsentrasi",
    "volatility": "Volatilitas",
    "scenario_loss": f"Rugi skenario {MINUS}20%",
}
LEVEL_TEXT = {"high": "tinggi", "medium": "sedang", "low": "rendah"}

_TALLY = re.compile(r"^(?P<rule>X1|X2|N) (?P<met>\d+)/(?P<total>\d+)(?: \((?P<failed>[^)]*)\))?$")
_BLOCKED = re.compile(r"^(?P<rule>X1|X2|N) blocked: (?P<block>\S+)$")

Renderer = Callable[[Mapping[str, Any], datetime], list[str]]


# --- plain-text helpers (also used by the final report) -----------------------------------------------


def _dec(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    return Decimal(str(value))


def money(value: Any, *, signed: bool = False) -> str:
    """``Rp10.000`` (``idr``), ``-`` when unknown."""
    return UNKNOWN if value is None else idr(value, signed=signed)


def unit_price(value: Any) -> str:
    """Price per unit in rupiah (``price``), ``-`` when unknown."""
    return UNKNOWN if value is None else price(value)


def amount(value: Any) -> str:
    """Quantity or plain decimal number (``qty``), ``-`` when unknown."""
    return UNKNOWN if value is None else qty(value)


def signed_pct(value: Any, decimals: int = 1) -> str:
    """``+1,2%`` or a minus sign and ``0,4%`` (``pct``), ``-`` when unknown."""
    return UNKNOWN if value is None else pct(value, decimals=decimals)


def number(value: Any, decimals: int = 2) -> str:
    """``1,23``, with the typographic minus sign below zero; ``-`` when unknown."""
    parsed = _dec(value)
    if parsed is None:
        return UNKNOWN
    rounded = parsed.quantize(Decimal(1).scaleb(-decimals), rounding=ROUND_HALF_EVEN)
    return f"{MINUS if rounded < 0 else ''}{abs(rounded)}".replace(".", ",")


def percent(value: Any, decimals: int = 1) -> str:
    """``12,5%`` without a plus sign; ``-`` when unknown."""
    text = number(value, decimals)
    return text if text == UNKNOWN else f"{text}%"


def parse_time(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    moment = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if moment.tzinfo is None:
        raise ValueError("timestamps in notification data must include a time zone")
    return moment


def when(value: Any) -> str:
    """``21 Des 2026 07:00 WIB``."""
    moment = parse_time(value)
    return UNKNOWN if moment is None else format_wib(moment, with_utc=False)


def when_short(value: Any) -> str:
    """``21 Des 07:00`` (WIB)."""
    moment = parse_time(value)
    if moment is None:
        return UNKNOWN
    return f"{format_date_wib(moment)[:-5]} {moment.astimezone(WIB):%H:%M}"


def date_text(value: Any) -> str:
    """``21 Des 2026`` (WIB)."""
    moment = parse_time(value)
    return UNKNOWN if moment is None else format_date_wib(moment)


def duration(seconds: Any) -> str:
    return UNKNOWN if seconds is None else format_duration(float(seconds))


def short_hash(value: Any) -> str:
    return UNKNOWN if not value else f"{str(value)[:12]}…"


def condition_text(name: str) -> str:
    return CONDITION_TEXT.get(name, name)


def rule_text(rule: str) -> str:
    return RULE_TEXT.get(rule, rule)


def reason_text(code: str, *, detail: bool = False) -> str:
    """One reason code of a decision in Indonesian.

    Tallies such as ``X1 3/4 (macd_hist_negative)`` name the missing conditions when ``detail`` is set or when
    only one condition is missing. Unknown codes are returned as they are.
    """
    if code in RULE_TEXT:
        return RULE_TEXT[code]
    if code in REASON_TEXT:
        return REASON_TEXT[code]
    tally = _TALLY.match(code)
    if tally:
        met, total = int(tally["met"]), int(tally["total"])
        text = f"{tally['rule']} {met}/{total} syarat"
        failed = [name for name in (tally["failed"] or "").split(", ") if name]
        if failed and (detail or total - met == 1):
            text += ", belum: " + ", ".join(condition_text(name) for name in failed)
        return text
    blocked = _BLOCKED.match(code)
    if blocked:
        return f"{blocked['rule']} terpenuhi, tetapi {BLOCK_TEXT.get(blocked['block'], blocked['block'])}"
    kind, _, timeframe = code.partition(":")
    if kind == "latest_candle" and timeframe:
        return f"candle {timeframe} terakhir belum ada"
    if kind == "history" and timeframe:
        return f"histori {timeframe} kurang"
    return code


def reasons_text(reasons: Sequence[Any], *, detail: bool = False) -> str:
    texts = [reason_text(str(code), detail=detail) for code in reasons]
    return "; ".join(text for text in texts if text) or UNKNOWN


def action_text(action: Any, reasons: Sequence[Any] = ()) -> str:
    """``tahan``, ``tunggu`` (hold without a position), ``masuk``, ``pembelian awal``, ``keluar`` or
    ``dilewati``."""
    codes = [str(code) for code in reasons]
    if action == "hold" and codes and codes[0] == "wait":
        return "tunggu"
    if action == "enter" and "initial_allocation" in codes:
        return "pembelian awal"
    return ACTION_TEXT.get(str(action), str(action))


def almost_text(rules: Sequence[Mapping[str, Any]]) -> str:
    """``X1 3/4, belum: histogram MACD 4h negatif; N 5/5 terpenuhi, tetapi belum 24 jam sejak keluar``."""
    parts = []
    for rule in rules:
        text = f"{rule.get('rule')} {rule.get('met')}/{rule.get('total')}"
        if rule.get("blocked"):
            text += f" terpenuhi, tetapi {BLOCK_TEXT.get(str(rule['blocked']), str(rule['blocked']))}"
        elif rule.get("failed"):
            text += ", belum: " + ", ".join(condition_text(str(name)) for name in rule["failed"])
        parts.append(text)
    return "; ".join(parts) or UNKNOWN


def trend_text(value: Any) -> str:
    return TREND_TEXT.get(str(value), UNKNOWN) if value else UNKNOWN


def trends_text(trends: Mapping[str, Any]) -> str:
    """``1d turun, 4h turun, 1h naik, 15m naik, 5m netral``."""
    parts = [f"{tf} {trend_text(trends.get(tf))}" for tf in TIMEFRAME_ORDER if tf in trends]
    return ", ".join(parts) or UNKNOWN


def mtf_text(note: Any) -> str:
    return MTF_TEXT.get(str(note), str(note)) if note else UNKNOWN


def structure_text(value: Any) -> str:
    return STRUCTURE_TEXT.get(str(value), str(value)) if value else UNKNOWN


def pattern_text(hit: Mapping[str, Any]) -> str:
    """``hammer 1h (naik, 4/5 cek konteks)``."""
    name = str(hit.get("name") or "")
    direction = DIRECTION_TEXT.get(str(hit.get("direction")), str(hit.get("direction")))
    checks = f"{hit.get('passed')}/5 cek konteks"
    return f"{PATTERN_TEXT.get(name, name)} {hit.get('timeframe')} ({direction}, {checks})"


def account_text(account: Mapping[str, Any]) -> str:
    """What an account is: ``strategi risk_overlay_v1``, ``beli-tahan BTC`` and so on."""
    code = str(account.get("code") or "")
    if account.get("kind") == "strategy":
        return f"strategi {account.get('strategy') or code}"
    if code == "bh_ew5":
        return "beli-tahan semua aset, bobot sama"
    if code == "kas" or account.get("strategy") == "cash":
        return "kas tanpa bunga"
    if code.startswith("bh_"):
        return f"beli-tahan {code[3:].upper()}"
    return code


def fear_greed_text(fear_greed: Mapping[str, Any] | None) -> str:
    """``Fear & Greed: 25/100 (Extreme Fear) · 7 hari lalu 31 · sumber Alternative.me`` (plain text)."""
    if not fear_greed or not fear_greed.get("available") or fear_greed.get("value") is None:
        return "Fear & Greed: belum tersedia"
    label = f" ({fear_greed['classification']})" if fear_greed.get("classification") else ""
    before = fear_greed.get("value_7d")
    parts = [
        f"Fear & Greed: {fear_greed['value']}/100{label}",
        f"7 hari lalu {UNKNOWN if before is None else before}",
    ]
    if fear_greed.get("source"):
        source = str(fear_greed["source"])
        parts.append(f"sumber {FNG_SOURCE_TEXT.get(source, source)}")
    return " · ".join(parts)


def clock_text(value: Any) -> str:
    """``06:45`` (WIB)."""
    moment = parse_time(value)
    return UNKNOWN if moment is None else f"{moment.astimezone(WIB):%H:%M}"


def _community_line(community: Mapping[str, Any], cap: int) -> str:
    rows = _mappings(community.get("assets"))
    if not rows:
        return "Percakapan Bluesky 24 jam: belum tersedia"
    shown = max(cap, 1)
    parts = [
        f"{esc(row.get('asset') or '?')} {esc(amount(row.get('mentions_24h')))} "
        f"(z {esc(number(row.get('z'), 1))})"
        for row in rows[:shown]
    ]
    if len(rows) > shown:
        parts.append(f"… dan {len(rows) - shown} lainnya")
    return f"Percakapan Bluesky 24 jam: {' · '.join(parts)} · data tipis, bukan sinyal"


def _news_line(item: Mapping[str, Any]) -> str:
    impact = str(item.get("impact") or UNKNOWN)
    parts = [f"• [{esc(IMPACT_TEXT.get(impact, impact))}] {esc(item.get('title') or UNKNOWN)}"]
    sources = [str(source) for source in item.get("sources") or []]
    if sources:
        more = len(sources) - NEWS_SOURCES_SHOWN
        parts.append(
            esc(" + ".join(sources[:NEWS_SOURCES_SHOWN]) + (f" + {more} lainnya" if more > 0 else ""))
        )
    parts.append(f"{esc(clock_text(item.get('first_seen_at')))} WIB")
    assets = [str(asset) for asset in item.get("assets") or []]
    if assets:
        parts.append(esc(", ".join(assets)))
    return " · ".join(parts)


def _news_lines(news: Mapping[str, Any], cap: int) -> list[str]:
    if not news:
        return ["Berita terverifikasi 24 jam: belum tersedia (modul berita belum berjalan)."]
    lines = [
        "",
        f"<b>Berita terverifikasi 24 jam</b> (maks. {NEWS_ITEMS_SHOWN} · "
        f"{esc(amount(news.get('verified_24h')))} terverifikasi dari {esc(amount(news.get('relevant_24h')))} "
        "relevan)",
    ]
    items = [_news_line(item) for item in _mappings(news.get("items"))]
    lines += capped(items, min(cap, NEWS_ITEMS_SHOWN)) if items else ["Tidak ada berita terverifikasi."]
    return lines


def _risk_value(item: Mapping[str, Any]) -> str:
    value, unit = item.get("value"), item.get("unit")
    if item.get("code") == "extreme_conditions":
        # The reason sits in the detail (app/paper/observations.py): Fear & Greed and/or the ATR% percentile.
        detail = item.get("detail")
        detail = detail if isinstance(detail, Mapping) else {}
        parts = []
        if detail.get("fear_greed") is not None:
            parts.append(f"Fear & Greed {number(detail['fear_greed'], 0)}")
        if detail.get("atr_percentile_1d") is not None:
            parts.append(f"persentil ATR% 1d {number(detail['atr_percentile_1d'], 0)}")
        if parts:
            return ", ".join(parts)
    if value is None:
        return UNKNOWN
    if unit == "pct":
        return percent(value, 1)
    if unit == "pp":
        return f"{number(value, 1)} pp"
    if unit == "percentile":
        return f"persentil {number(value, 0)}"
    if unit == "count":
        return amount(value)
    return number(value, 2)


def _risk_line(index: int, item: Mapping[str, Any]) -> str:
    code = str(item.get("code") or UNKNOWN)
    title = RISK_TEXT.get(code, code) + (f" {item['asset']}" if item.get("asset") else "")
    level = str(item.get("level") or UNKNOWN)
    return f"{index}. {esc(title)}: {esc(_risk_value(item))} ({esc(LEVEL_TEXT.get(level, level))})"


def _scenario_line(scenario: Mapping[str, Any], cost_model: Any) -> str:
    if not scenario:
        return f"Skenario {MINUS}20%: belum tersedia"
    beta = "beta ke BTC, sebagian beta asumsi 1" if scenario.get("assumption") else "beta ke BTC"
    line = (
        f"Skenario {esc(signed_pct(scenario.get('shock_pct'), 0))} ({beta}): "
        f"jika keluar {esc(money(scenario.get('value_exit_idr')))} · "
        f"jika tahan {esc(money(scenario.get('value_hold_idr')))}"
    )
    return line + (f" · biaya asumsi {esc(cost_model)}" if cost_model else "")


def _risk_lines(risks: Mapping[str, Any], cap: int) -> list[str]:
    if not risks:
        return ["Risiko utama: belum tersedia (belum ada laporan risiko hari ini)."]
    lines = ["", f"<b>Risiko utama</b> (akun simulasi utama · {esc(clock_text(risks.get('as_of')))} WIB)"]
    items = [_risk_line(index, item) for index, item in enumerate(_mappings(risks.get("items")), start=1)]
    lines += capped(items, max(cap, 1)) if items else ["Tidak ada risiko di atas ambang."]
    lines.append(_scenario_line(_section(risks, "scenario"), risks.get("cost_model")))
    return lines


def capped(lines: Sequence[str], cap: int) -> list[str]:
    """The first ``cap`` lines and "… dan N lainnya" for the rest."""
    if len(lines) <= cap:
        return list(lines)
    return [*lines[:cap], f"… dan {len(lines) - cap} lainnya"]


def _fitted(build: Callable[[int], list[str]]) -> list[str]:
    lines: list[str] = []
    for cap in LIST_CAPS:
        lines = build(cap)
        if len("\n".join(lines)) <= MAX_MESSAGE_LENGTH:
            break
    return lines


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    return [item for item in value or [] if isinstance(item, Mapping)]


def _section(data: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = data.get(key)
    return value if isinstance(value, Mapping) else {}


def _by_rank(accounts: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Ranked accounts first, best first; the others keep their order."""
    return sorted(accounts, key=lambda a: (a.get("rank") is None, a.get("rank") or 0))


def _day_text(run: Mapping[str, Any]) -> str:
    day, days = run.get("day"), run.get("days")
    if day is None or days is None:
        return "Hari -"
    return f"Hari {int(day)}/{int(days)}" if int(day) > 0 else "Belum mulai"


# --- shared lines ----------------------------------------------------------------------------------------


def _account_line(account: Mapping[str, Any]) -> str:
    code = esc(account.get("code") or "?")
    name = f"<b>{code}</b>" if account.get("kind") == "strategy" else code
    if account.get("liquidation_value_idr") is None:
        return f"• {name}: belum ada nilai"
    rank = f"#{int(account['rank'])} " if account.get("rank") else ""
    pnl = f"{money(account.get('pnl_idr'), signed=True)} ({signed_pct(account.get('pnl_pct'))})"
    return (
        f"• {rank}{name} {esc(money(account['liquidation_value_idr']))} · P/L {esc(pnl)} · "
        f"pasar {esc(money(account.get('market_value_idr')))}"
    )


def _sleeve_line(sleeve: Mapping[str, Any]) -> str:
    asset = esc(sleeve.get("asset") or "?")
    share = f" ({esc(percent(sleeve['share_pct']))})" if sleeve.get("share_pct") is not None else ""
    if sleeve.get("holding"):
        return (
            f"• {asset}: dipegang {esc(money(sleeve.get('value_idr')))}{share} · "
            f"{esc(amount(sleeve.get('quantity')))} {asset}"
        )
    line = f"• {asset}: kas {esc(money(sleeve.get('cash_idr')))}{share}"
    if sleeve.get("last_fill_side") == "sell" and sleeve.get("last_fill_time"):
        line += f" · keluar {esc(when_short(sleeve['last_fill_time']))}"
    return line


def _decision_line(decision: Mapping[str, Any]) -> str:
    reasons = [str(r) for r in decision.get("reasons") or []]
    action = action_text(decision.get("action"), reasons)
    if decision.get("action") in ("enter", "exit"):
        action = action.upper()
    shown = reasons[1:] if reasons and reasons[0] in ("hold", "wait") else reasons
    line = (
        f"• {esc(when_short(decision.get('decision_time')))} {esc(decision.get('asset') or '?')} "
        f"{esc(action)}: {esc(reasons_text(shown))}"
    )
    if decision.get("late"):
        line += f" · terlambat {esc(duration(decision.get('late_s')))}"
    return line


def _almost_line(item: Mapping[str, Any]) -> str:
    return (
        f"• {esc(when_short(item.get('decision_time')))} {esc(item.get('asset') or '?')}: "
        f"{esc(almost_text(_mappings(item.get('rules'))))}"
    )


def _fill_line(fill: Mapping[str, Any]) -> str:
    asset = esc(fill.get("asset") or "?")
    side = str(fill.get("side") or "")
    paid = "bayar" if side == "buy" else "terima"
    line = (
        f"• {esc(when_short(fill.get('fill_time')))} {esc(SIDE_TEXT.get(side, side.upper()))} {asset} "
        f"{esc(amount(fill.get('quantity')))} @ {esc(unit_price(fill.get('mid_price_idr')))} · "
        f"{paid} {esc(money(fill.get('cash_idr')))} · biaya {esc(money(fill.get('costs_idr')))}"
    )
    if fill.get("pnl_idr") is not None:
        line += f" · P/L {esc(money(fill['pnl_idr'], signed=True))} ({esc(signed_pct(fill.get('pnl_pct')))})"
    if fill.get("initial"):
        line += " · pembelian awal"
    return line


def _counts_line(counts: Mapping[str, Any], waiting: Any) -> str:
    hold = int(counts.get("hold") or 0)
    wait = int(waiting or 0)
    return (
        f"Tahan {hold - wait} · tunggu di kas {wait} · masuk {int(counts.get('enter') or 0)} · "
        f"keluar {int(counts.get('exit') or 0)} · dilewati {int(counts.get('skip') or 0)}"
    )


def _rank_line(rank: Mapping[str, Any]) -> list[str]:
    if rank.get("position") is None:
        return []
    of = int(rank.get("of") or 0)
    return [f"Posisi utama: peringkat {int(rank['position'])} dari {of} akun (nilai likuidasi)."]


def _account_lines(data: Mapping[str, Any], cap: int, *, describe: bool = False) -> list[str]:
    accounts = _mappings(data.get("accounts"))
    if not accounts:
        return ["Belum ada akun."]
    rows = [_account_line(a) + (f" · {esc(account_text(a))}" if describe else "") for a in _by_rank(accounts)]
    return capped(rows, max(cap, 9)) + _rank_line(_section(data, "rank"))


def _unmarked_fills(data: Mapping[str, Any], sleeves: Sequence[Mapping[str, Any]]) -> list[str]:
    """Values and sleeves are those of the hourly mark at ``as_of``, which counts only fills before its hour.
    A later fill (the initial buys a minute after T0, or a trade since the mark) is named, so the reply does
    not contradict the trade message the user just received."""
    mark = parse_time(data.get("as_of"))
    if mark is None:
        return []
    groups: dict[tuple[str, str], list[str]] = {}
    for sleeve in sleeves:
        filled = parse_time(sleeve.get("last_fill_time"))
        if filled is None or filled < mark:
            continue
        side = SIDE_TEXT.get(str(sleeve.get("last_fill_side") or ""), "?").lower()
        groups.setdefault((side, when_short(filled)), []).append(str(sleeve.get("asset") or "?"))
    if not groups:
        return []
    parts = "; ".join(f"{', '.join(assets)} {side} {moment}" for (side, moment), assets in groups.items())
    return [esc(f"Belum termasuk di atas (transaksi sesudah {when_short(mark)}): {parts}.")]


def _sleeve_lines(data: Mapping[str, Any], cap: int, title: str) -> list[str]:
    sleeves = _mappings(_section(data, "utama").get("sleeves"))
    if not sleeves:
        return []
    return [
        "",
        title,
        *capped([_sleeve_line(s) for s in sleeves], max(cap, 5)),
        *_unmarked_fills(data, sleeves),
    ]


# --- engine notices ----------------------------------------------------------------------------------


def _render_started(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    def build(cap: int) -> list[str]:
        lines = [
            f"🚀 <b>PAPER TRADING DIMULAI</b> · <code>{esc(data.get('code') or '-')}</code>",
            LABEL_LINE,
            f"Periode: {esc(when(data.get('t0')))} s.d. {esc(when(data.get('t_end')))}",
            f"Modal setiap akun: {esc(money(data.get('capital_idr')))}. Akun utama mengikuti strategi; "
            "benchmark memakai harga, fill, dan biaya yang sama.",
        ]
        fills = _mappings(data.get("fills"))
        if fills:
            rows = [
                f"• {esc(f.get('asset') or '?')}: {esc(money(f.get('cash_idr')))} @ "
                f"{esc(unit_price(f.get('mid_price_idr')))} · {esc(amount(f.get('quantity')))} "
                f"{esc(f.get('asset') or '')} · {esc(when_short(f.get('fill_time')))}"
                for f in fills
            ]
            lines += ["", "<b>Pembelian awal akun utama</b>", *capped(rows, cap)]
        lines += [
            "",
            f"Dibekukan: konfigurasi <code>{esc(short_hash(data.get('config_sha256')))}</code> · "
            f"kode <code>{esc(short_hash(data.get('code_sha256')))}</code>",
        ]
        return lines

    return _fitted(build)


def _trade_reason(reasons: Sequence[str], initial: bool) -> list[str]:
    if initial:
        return [f"Alasan: {esc(REASON_TEXT['initial_allocation'])} (alokasi awal setiap kantong)"]
    if reasons and reasons[0] in RULE_TEXT:
        head = reasons[0]
        lines = [f"Alasan: {esc(RULE_TEXT[head])} ({esc(RULE_DETAIL[head])})"]
        if len(reasons) > 1:
            lines.append(f"Status aturan: {esc(reasons_text(reasons[1:], detail=True))}")
        return lines
    return [f"Alasan: {esc(reasons_text(reasons, detail=True))}"]


def _render_trade(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    asset = esc(data.get("asset") or "?")
    side = str(data.get("side") or "")
    reasons = [str(r) for r in data.get("reasons") or []]
    initial = bool(data.get("initial")) or "initial_allocation" in reasons
    icon = "🟢" if side == "buy" else "🔴"
    lines = [
        f"{icon} <b>{esc(SIDE_TEXT.get(side, side.upper()))} {asset}</b> · akun utama",
        LABEL_LINE,
        *_trade_reason(reasons, initial),
        f"Keputusan: {esc(when(data.get('decision_time')))} · fill: {esc(when(data.get('fill_time')))}",
    ]
    quote = f"Harga: {esc(unit_price(data.get('mid_price_idr')))}"
    if data.get("price_usdt") is not None and data.get("usdt_idr") is not None:
        quote += f" ({esc(amount(data['price_usdt']))} USDT {TIMES} USDT/IDR {esc(amount(data['usdt_idr']))})"
    if data.get("idx_price_idr") is not None:
        quote += f" · IDX {esc(unit_price(data['idx_price_idr']))}"
    paid = "dibayar" if side == "buy" else "diterima"
    lines += [
        quote,
        f"Jumlah: {esc(amount(data.get('quantity')))} {asset} · {paid} {esc(money(data.get('cash_idr')))}",
        f"Biaya: fee {esc(money(data.get('fee_idr')))} · pajak {esc(money(data.get('tax_idr')))} · "
        f"slippage {esc(money(data.get('slippage_idr')))} (sudah termasuk)",
    ]
    if side == "sell" and data.get("pnl_idr") is not None:
        pnl = f"{money(data['pnl_idr'], signed=True)} ({signed_pct(data.get('pnl_pct'))})"
        lines.append(f"P/L round trip: {esc(pnl)} dari modal masuk {esc(money(data.get('entry_cash_idr')))}")
    if data.get("sleeve_cash_after_idr") is not None:
        lines.append(f"Kas kantong {asset} sesudahnya: {esc(money(data['sleeve_cash_after_idr']))}")
    late_s = data.get("late_s")
    if late_s is not None and float(late_s) > float(data.get("late_after_s") or LATE_AFTER_S):
        lines.append(
            f"⚠️ Diproses {esc(duration(late_s))} setelah waktu keputusan: fill memakai harga saat diproses, "
            "bukan harga saat keputusan."
        )
    return lines


def _render_incident(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    reason = str(data.get("reason") or "")
    # The engine builds the fill_cancelled notice as {"reason": "fill_cancelled", **details}, so the details'
    # own "reason" (no_price, nothing_to_buy, nothing_to_sell) replaces it. Both shapes are accepted.
    if reason == "fill_cancelled" or (reason in CANCEL_TEXT and "decision_id" in data):
        return _fill_cancelled(data, str(data.get("cause") or reason))
    if reason == "frozen_hash_mismatch":
        return _hash_mismatch(data)
    if reason == "markets_missing":
        return _markets_missing(data)
    details = ", ".join(f"{key}={value}" for key, value in data.items() if key != "reason")
    lines = [
        "⚠️ <b>GANGGUAN PAPER TRADING</b>",
        LABEL_LINE,
        f"Jenis: <code>{esc(reason or 'tidak diketahui')}</code>",
    ]
    if details:
        lines.append(f"Rincian: <code>{esc(details[:300])}</code>")
    return lines


def _fill_cancelled(data: Mapping[str, Any], cause: str) -> list[str]:
    asset = esc(data.get("asset") or "?")
    return [
        f"⚠️ <b>FILL PAPER DIBATALKAN</b> · {asset}",
        LABEL_LINE,
        f"Keputusan: {esc(action_text(data.get('action')))} · menit fill "
        f"{esc(when(data.get('fill_minute')))}",
        f"Penyebab: {esc(CANCEL_TEXT.get(cause, cause or 'tidak diketahui'))}.",
        f"Dampak: transaksi ini tidak terjadi; kantong {asset} tetap seperti sebelumnya. "
        "Jadwal keputusan berikutnya tetap berjalan.",
    ]


def _hash_line(label: str, expected: Any, found: Any) -> str:
    state = "sama" if expected == found else "berbeda"
    return (
        f"• {label}: dibekukan <code>{esc(short_hash(expected))}</code>, sekarang "
        f"<code>{esc(short_hash(found))}</code> ({state})"
    )


def _hash_mismatch(data: Mapping[str, Any]) -> list[str]:
    return [
        "🛑 <b>PAPER TRADING BERHENTI</b>",
        LABEL_LINE,
        "Hash kode atau konfigurasi berbeda dari yang dibekukan.",
        _hash_line("Kode", data.get("code_expected"), data.get("code_found")),
        _hash_line("Konfigurasi", data.get("config_expected"), data.get("config_found")),
        "Dampak: tidak ada keputusan, fill, atau nilai per jam sampai kode dan konfigurasi yang dibekukan "
        "dipakai lagi. Perubahan strategi hanya lewat prosedur (Blueprint §3).",
    ]


def _markets_missing(data: Mapping[str, Any]) -> list[str]:
    assets = [str(a) for a in data.get("assets") or []]
    missing = (
        f"Pasar Binance USDT belum ada: {esc(', '.join(assets))}."
        if assets
        else f"Pasar kurs {esc(data.get('fx') or 'USDTIDR')} belum ada."
    )
    return [
        "⚠️ <b>PAPER TRADING BELUM BISA MULAI</b>",
        LABEL_LINE,
        missing,
        "Dampak: pembelian awal ditunda; engine mencoba lagi otomatis.",
    ]


def _closed_rows(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    capital = _dec(data.get("capital_idr"))
    rows: list[dict[str, Any]] = []
    for code, value in _section(data, "final").items():
        row: dict[str, Any] = {"code": str(code), "kind": "strategy" if code == "utama" else "benchmark"}
        if isinstance(value, Mapping) and value.get("liquidation_value_idr") is not None:
            liquid = Decimal(str(value["liquidation_value_idr"]))
            pnl = None if not capital else liquid - capital
            row |= {
                "ts": value.get("ts"),
                "liquidation_value_idr": liquid,
                "market_value_idr": value.get("market_value_idr"),
                "pnl_idr": pnl,
                "pnl_pct": None if pnl is None or not capital else pnl / capital * 100,
            }
        rows.append(row)
    values = [row["liquidation_value_idr"] for row in rows if row.get("liquidation_value_idr") is not None]
    for row in rows:
        if row.get("liquidation_value_idr") is not None:
            row["rank"] = 1 + sum(1 for other in values if other > row["liquidation_value_idr"])
    return rows


def _render_closed(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    rows = _closed_rows(data)
    stamp = next((row["ts"] for row in rows if row.get("ts")), None)

    def build(cap: int) -> list[str]:
        title = "🏁 <b>PAPER TRADING SELESAI</b>"
        if data.get("code"):
            title += f" · <code>{esc(data['code'])}</code>"
        entries = []
        for row in _by_rank(rows):
            line = _account_line(row)
            if row.get("pnl_idr") is None and row.get("liquidation_value_idr") is not None:
                name = f"<b>{esc(row['code'])}</b>" if row["kind"] == "strategy" else esc(row["code"])
                line = (
                    f"• #{int(row['rank'])} {name} {esc(money(row['liquidation_value_idr']))} · "
                    f"pasar {esc(money(row.get('market_value_idr')))}"
                )
            entries.append(line)
        return [
            title,
            LABEL_LINE,
            "",
            f"<b>Nilai akhir</b> (nilai likuidasi setelah biaya jual · {esc(when(stamp))})",
            *capped(entries, max(cap, 9)),
            "",
            "Metrik dan status kesiapan dihitung terpisah dan masuk laporan akhir "
            "(PAPER_TRADING_30_DAY_FINAL_REPORT.md). Untung atau rugi tidak menentukan status.",
        ]

    return _fitted(build)


# --- reports from app/paper/report.py --------------------------------------------------------------------


def _briefing_lines(row: Mapping[str, Any]) -> list[str]:
    asset = esc(row.get("asset") or "?")
    if not row.get("available", True):
        return [f"• <b>{asset}</b>: data pasar tidak tersedia"]
    lines = [
        f"• <b>{asset}</b> {esc(unit_price(row.get('price_idr')))} · 24 jam "
        f"{esc(signed_pct(row.get('change_24h_pct')))} · 7 hari {esc(signed_pct(row.get('change_7d_pct')))}",
        f"  Tren {esc(trends_text(_section(row, 'trends')))} {ARROW} {esc(mtf_text(row.get('mtf_note')))}",
    ]
    details = [
        f"RSI 1d {esc(number(row.get('rsi14_1d'), 1))}",
        f"ATR 4h {esc(percent(row.get('atr14_pct_4h'), 2))}",
        f"struktur 4h {esc(structure_text(row.get('structure_4h')))}",
    ]
    patterns = _mappings(row.get("patterns"))
    if patterns:
        shown = ", ".join(pattern_text(p) for p in patterns[:PATTERNS_PER_ASSET])
        more = len(patterns) - PATTERNS_PER_ASSET
        details.append(f"pola {esc(shown)}" + (f" … dan {more} lainnya" if more > 0 else ""))
    lines.append("  " + " · ".join(details))
    if row.get("missing"):
        lines.append(f"  Data belum lengkap: {esc(reasons_text(row['missing']))}")
    return lines


def _daily_lines(data: Mapping[str, Any], produced_at: datetime, cap: int) -> list[str]:
    generated = data.get("generated_at") or produced_at
    lines = [
        f"📋 <b>LAPORAN HARIAN PAPER TRADING</b> · {esc(_day_text(_section(data, 'run')))} · "
        f"{esc(date_text(generated))}",
        LABEL_LINE,
        "",
        f"<b>Briefing pasar</b> (harga BUSD = Binance USDT {TIMES} USDT/IDR; perubahan dalam USDT)",
    ]
    market = _section(data, "market")
    blocks = [_briefing_lines(row) for row in _mappings(market.get("assets"))]
    shown = max(cap, 1)
    for block in blocks[:shown]:
        lines += block
    if len(blocks) > shown:
        lines.append(f"… dan {len(blocks) - shown} lainnya")
    if not blocks:
        lines.append("Data pasar belum tersedia.")
    lines += [
        esc(fear_greed_text(_section(market, "fear_greed"))),
        _community_line(_section(market, "community"), cap),
        *_news_lines(_section(market, "news"), cap),
        *_risk_lines(_section(market, "risks"), cap),
        "",
        f"<b>Nilai akun</b> (nilai likuidasi setelah biaya jual · {esc(when(data.get('as_of')))})",
        *_account_lines(data, cap),
        *_sleeve_lines(data, cap, "<b>Alokasi utama</b> (kas atau aset dipegang)"),
    ]
    decisions = _section(data, "decisions")
    lines += [
        "",
        "<b>Keputusan 24 jam</b> (akun utama)",
        _counts_line(_section(decisions, "counts"), decisions.get("waiting")),
        *capped([_decision_line(d) for d in _mappings(decisions.get("trades"))], cap),
    ]
    almost = _mappings(decisions.get("almost"))
    if almost:
        lines.append("Hampir terpicu (semua syarat kecuali satu, atau tertahan batas waktu):")
        lines += capped([_almost_line(item) for item in almost], cap)
    fills = _mappings(data.get("trades"))
    lines += ["", "<b>Transaksi 24 jam</b> (akun utama)"]
    lines += capped([_fill_line(f) for f in fills], cap) if fills else ["Tidak ada transaksi."]
    if int(data.get("benchmark_fills") or 0):
        lines.append(f"Fill benchmark dalam 24 jam: {int(data['benchmark_fills'])}.")
    return lines


def _render_daily(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    return _fitted(lambda cap: _daily_lines(data, produced_at, cap))


def _sharpe_lines(accounts: Sequence[Mapping[str, Any]]) -> list[str]:
    with_value = [a for a in accounts if a.get("sharpe") is not None]
    if not with_value:
        have = max((int(a.get("daily_returns") or 0) for a in accounts), default=0)
        return [f"Sharpe: belum dihitung (perlu ≥ 20 return harian; baru {have})."]
    lines = []
    for account in with_value:
        interval = account.get("sharpe_interval")
        bounds = ""
        if isinstance(interval, Sequence) and len(interval) == 2:
            bounds = f" (interval 95% {number(interval[0])} s.d. {number(interval[1])})"
        lines.append(f"• Sharpe {esc(account.get('code'))}: {esc(number(account['sharpe']))}{esc(bounds)}")
    return lines


def _round_trip_lines(trips: Mapping[str, Any]) -> list[str]:
    if not trips:
        return ["Round trip: belum bisa dihitung."]
    count = int(trips.get("count") or 0)
    open_legs = int(trips.get("open_legs") or 0)
    if count == 0:
        return [f"Belum ada round trip yang ditutup · posisi terbuka {open_legs}."]
    win = (
        f"win rate {percent(trips.get('win_rate_pct'))} (Wilson 95%: {percent(trips.get('wilson_lo_pct'))}"
        f"{EN_DASH}{percent(trips.get('wilson_hi_pct'))})"
    )
    averages = [
        f"{label} {text}"
        for label, text in (
            ("rata-rata untung", money(trips.get("avg_win_idr"), signed=True)),
            ("rata-rata rugi", money(trips.get("avg_loss_idr"), signed=True)),
            ("profit factor", number(trips.get("profit_factor"))),
            ("total", money(trips.get("total_pnl_idr"), signed=True)),
        )
        if text != UNKNOWN
    ]
    lines = [
        f"{count} ditutup · menang {int(trips.get('wins') or 0)} · kalah {int(trips.get('losses') or 0)} · "
        f"{esc(win)}",
    ]
    if averages:
        joined = " · ".join(averages)
        lines.append(esc(joined[0].upper() + joined[1:]))
    if trips.get("avg_r") is not None:
        r_count = int(trips.get("r_count") or 0)
        lines.append(f"Rata-rata R {esc(number(trips['avg_r']))} ({r_count} trip dengan 1R)")
    lines.append(f"Posisi terbuka: {open_legs} kantong.")
    return lines


def _exit_line(item: Mapping[str, Any]) -> str:
    changes = _section(item, "changes_pct")
    parts = [
        f"{label} {signed_pct(changes.get(key)) if changes.get(key) is not None else 'belum'}"
        for key, label in EXIT_HORIZONS
    ]
    return (
        f"• {esc(item.get('asset') or '?')} {esc(when_short(item.get('exit_time')))} @ "
        f"{esc(unit_price(item.get('exit_price_idr')))}: {esc(' · '.join(parts))}"
    )


def _quality_lines(data: Mapping[str, Any]) -> list[str]:
    coverage = _section(data, "coverage")
    quality = _section(data, "data_quality")
    counts = {key: int(coverage.get(key) or 0) for key in ("on_time", "due", "late", "skipped", "missing")}
    lines = [
        f"Cakupan keputusan: {esc(percent(coverage.get('pct')))} ({counts['on_time']} dari {counts['due']} "
        f"tepat waktu) · terlambat {counts['late']} · dilewati {counts['skipped']} · tidak ada "
        f"{counts['missing']}",
    ]
    candles = _mappings(quality.get("candles_1m"))
    if candles:
        parts = " · ".join(f"{c.get('market')} {percent(c.get('pct'), 2)}" for c in candles)
        lines.append(f"Candle 1m lengkap: {esc(parts)}")
    spreads = [s for s in _mappings(quality.get("idx_vs_busd")) if s.get("median_pct") is not None]
    if spreads:
        parts = " · ".join(f"{s.get('asset')} {signed_pct(s.get('median_pct'), 2)}" for s in spreads)
        lines.append(f"IDX vs BUSD (median): {esc(parts)}")
    missing_marks = sum(int(v or 0) for v in _section(quality, "missing_marks").values())
    lines.append(
        f"Nilai per jam hilang: {missing_marks} · tengah malam UTC tanpa nilai: "
        f"{int(quality.get('missing_midnights') or 0)} · insiden: {int(quality.get('incidents') or 0)}"
    )
    accounting = _section(data, "accounting")
    if accounting:
        checked = int(accounting.get("checked") or 0)
        matched = checked - len(accounting.get("problems") or [])
        lines.append(f"Replay akuntansi vs nilai per jam terakhir: {matched} dari {checked} kantong cocok")
    return lines


def _weekly_lines(data: Mapping[str, Any], produced_at: datetime, cap: int) -> list[str]:
    generated = data.get("generated_at") or produced_at
    accounts = _mappings(data.get("accounts"))
    rows = []
    for account in _by_rank(accounts):
        line = _account_line(account)
        drawdown = _section(account, "drawdown_market")
        if account.get("liquidation_value_idr") is not None and drawdown:
            line += f" · DD {esc(percent(drawdown.get('max_pct')))}"
        rows.append(line)
    costs = _section(data, "costs")
    total, strategy = _section(costs, "all"), _section(costs, "utama_strategy")
    lines = [
        f"📊 <b>LAPORAN MINGGUAN PAPER TRADING</b> · {esc(_day_text(_section(data, 'run')))} · "
        f"{esc(date_text(generated))}",
        LABEL_LINE,
        "",
        f"<b>Akun sejak T0</b> (nilai likuidasi; DD = drawdown nilai pasar · {esc(when(data.get('as_of')))})",
        *(capped(rows, max(cap, 9)) if rows else ["Belum ada akun."]),
        *_rank_line(_section(data, "rank")),
        *_sharpe_lines(accounts),
        "",
        "<b>Round trip utama</b> (bersih biaya)",
        *_round_trip_lines(_section(data, "round_trips")),
        "",
        "<b>Biaya</b> (semua fill, semua akun)",
        f"fee {esc(money(total.get('fee_idr')))} · pajak {esc(money(total.get('tax_idr')))} · slippage "
        f"{esc(money(total.get('slippage_idr')))} · total {esc(money(total.get('total_idr')))}",
        f"Biaya strategi utama di luar pembelian awal: {esc(money(strategy.get('total_idr')))} "
        f"({esc(percent(strategy.get('pct_of_capital'), 2))} modal) · transaksi per kantong maks "
        f"{int(strategy.get('max_fills_per_sleeve') or 0)}",
    ]
    sleeves = _mappings(data.get("sleeves"))
    if sleeves:
        lines += [
            "",
            f"<b>Nilai keputusan per aset</b> (kantong utama {MINUS} kantong bh_ew5, nilai likuidasi)",
        ]
        rows = [
            f"• {esc(s.get('asset') or '?')}: {esc(money(s.get('difference_idr'), signed=True))} (utama "
            f"{esc(money(s.get('utama_idr')))} · bh_ew5 {esc(money(s.get('benchmark_idr')))})"
            for s in sleeves
        ]
        lines += capped(rows, max(cap, 5))
    exits = _mappings(data.get("exits"))
    lines += [
        "",
        "<b>Keluar vs tetap memegang</b> (perubahan harga sesudah keluar; negatif = penurunan terhindar)",
        *(capped([_exit_line(item) for item in exits], cap) if exits else ["Belum ada keluar."]),
        f"Whipsaw (keluar lalu masuk lagi lebih mahal dalam 72 jam): {int(data.get('whipsaws') or 0)}",
        "",
        "<b>Cakupan dan kualitas data</b>",
        *_quality_lines(data),
    ]
    return lines


def _render_weekly(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    return _fitted(lambda cap: _weekly_lines(data, produced_at, cap))


def _reply_lines(data: Mapping[str, Any], produced_at: datetime, cap: int) -> list[str]:
    run = _section(data, "run")
    if not run:
        return [
            "🧮 <b>PAPER TRADING</b>",
            LABEL_LINE,
            "Belum ada run paper trading. Run dibuat dan dibekukan sebelum T0 (Blueprint §3).",
        ]
    status = str(run.get("status") or "")
    lines = [
        f"🧮 <b>PAPER TRADING</b> · <code>{esc(run.get('code') or '-')}</code> · {esc(_day_text(run))} · "
        f"{esc(RUN_STATUS_TEXT.get(status, status))}",
        LABEL_LINE,
        f"Periode: {esc(when(run.get('t0')))} s.d. {esc(when(run.get('t_end')))} · modal per akun "
        f"{esc(money(run.get('capital_idr')))}",
    ]
    if not _mappings(data.get("accounts")):
        lines.append("Akun simulasi dibuat saat T0." if status in ("draft", "frozen") else "Belum ada akun.")
        return lines
    recent = _mappings(data.get("recent_decisions"))
    lines += [
        "",
        f"<b>Nilai akun</b> (nilai likuidasi · {esc(when(data.get('as_of')))})",
        *_account_lines(data, cap, describe=True),
        *_sleeve_lines(data, cap, "<b>Kantong utama</b>"),
        "",
        "<b>Keputusan terakhir</b> (akun utama)",
        *(capped([_decision_line(d) for d in recent], cap) if recent else ["Belum ada keputusan."]),
    ]
    return lines


def _render_reply_paper(data: Mapping[str, Any], produced_at: datetime) -> list[str]:
    return _fitted(lambda cap: _reply_lines(data, produced_at, cap))


PAPER_RENDERERS: dict[NotificationKind, Renderer] = {
    NotificationKind.PAPER_STARTED: _render_started,
    NotificationKind.PAPER_TRADE: _render_trade,
    NotificationKind.PAPER_DAILY: _render_daily,
    NotificationKind.PAPER_WEEKLY: _render_weekly,
    NotificationKind.PAPER_INCIDENT: _render_incident,
    NotificationKind.PAPER_CLOSED: _render_closed,
    NotificationKind.REPLY_PAPER: _render_reply_paper,
}
