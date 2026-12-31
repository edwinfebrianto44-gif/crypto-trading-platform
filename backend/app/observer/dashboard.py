"""The monitoring page: one self-contained HTML file from the observer's databases and ``results.json``.

It shows; it decides nothing. All text from feeds and from the model is escaped, and the page loads nothing
from elsewhere.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime
from html import escape
from typing import Any, Final

from app.core.timefmt import WIB
from app.observer.analysis import ASSETS

HORIZONS: Final = ("1", "4", "12", "24", "72", "168")
_EVENTS: Final = {
    "monetary_policy": "Kebijakan moneter",
    "macro_data": "Data ekonomi",
    "geopolitics": "Geopolitik",
    "regulation": "Regulasi",
    "legal_enforcement": "Hukum dan penindakan",
    "etf_fund_flows": "ETF dan arus dana",
    "institutional_treasury": "Pembelian institusi",
    "exchange_listing": "Bursa dan listing",
    "security_incident": "Peretasan dan keamanan",
    "network_upgrade": "Pembaruan jaringan",
    "adoption_partnership": "Adopsi dan kerja sama",
    "supply_onchain": "Pasokan dan on-chain",
    "market_move": "Laporan gerak harga",
    "opinion_forecast": "Opini dan ramalan",
    "other": "Lainnya",
}
_DIRECTION: Final = {
    "negative": "▼ negatif",
    "positive": "▲ positif",
    "neutral": "netral",
    "unclear": "tidak jelas",
}
_LINK: Final = {
    "direct": "langsung",
    "ecosystem": "ekosistem",
    "via_btc": "lewat BTC",
    "via_market": "lewat pasar",
    "mention": "hanya disebut",
}
_DURATION: Final = {
    "hours": "beberapa jam",
    "one_day": "1 hari",
    "few_days": "beberapa hari",
    "weeks": "mingguan",
    "unclear": "tidak jelas",
}
_CSS: Final = """
:root{color-scheme:light;--page:#f6f6f4;--card:#fff;--ink:#191919;--soft:#666;--line:#e3e3e0;--s1:#257de0;
--s2:#f47230;--good:#0aac23;--warn:#fbb315;--bad:#dc3c3d}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--page:#111;--card:#191919;--ink:#efefef;
--soft:#9c9c9c;--line:#333;--s1:#338ced;--s2:#e76624}}
*{box-sizing:border-box}body{margin:0;background:var(--page);color:var(--ink);
font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1180px;margin:auto;padding:24px 16px 64px}h1{font-size:24px;margin:0}
h2{font-size:18px;margin:0 0 4px}
p{margin:0 0 12px}.soft{color:var(--soft)}.card{background:var(--card);border:1px solid var(--line);
border-radius:10px;padding:18px;margin-top:16px;min-width:0}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-top:16px}
.tiles .card{margin:0;padding:14px}.tiles b{display:block;font-size:26px;line-height:1.2}
.two{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(440px,100%),1fr));gap:0 16px}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:14px}
th,td{text-align:left;padding:7px 10px 7px 0;border-bottom:1px solid var(--line);vertical-align:top}
th{font-weight:600;color:var(--soft)}td.n,th.n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.key{display:inline-flex;gap:6px;align-items:center;margin-right:16px;color:var(--soft)}
.key i{width:10px;height:10px;border-radius:3px}svg{display:block;width:100%;height:auto}
svg text{fill:var(--soft);font-size:12px}.hit{fill:transparent}.hit:hover{fill:var(--ink);fill-opacity:.06}
.state{white-space:nowrap}
.state i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px}
"""


def _when(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).astimezone(WIB).strftime("%d/%m %H:%M")


def _number(value: float, digits: int = 0) -> str:
    return f"{value:,.{digits}f}".translate(str.maketrans(",.", ".,"))


def _percent(value: float | None, digits: int = 2, *, sign: bool = True) -> str:
    if value is None:
        return "-"
    return f"{value * 100:{'+' if sign else ''}.{digits}f}%".replace(".", ",").replace("-", "\N{MINUS SIGN}")


def _table(head: Sequence[str], rows: Sequence[Sequence[str]], numeric: int = 1) -> str:
    """``rows`` hold safe HTML. Columns from ``numeric`` on are numbers."""
    if not rows:
        return "<p class=soft>Belum ada data.</p>"

    def klass(i: int) -> str:
        return " class=n" if i >= numeric else ""

    top = "".join(f"<th{klass(i)}>{h}</th>" for i, h in enumerate(head))
    body = "".join(
        "<tr>" + "".join(f"<td{klass(i)}>{c}</td>" for i, c in enumerate(row)) + "</tr>" for row in rows
    )
    return f"<div class=scroll><table><thead><tr>{top}</tr></thead><tbody>{body}</tbody></table></div>"


def _legend(names: Sequence[tuple[str, str]]) -> str:
    return (
        "<p>"
        + "".join(f"<span class=key><i style='background:{c}'></i>{n}</span>" for n, c in names)
        + "</p>"
    )


def _counts(db: sqlite3.Connection | None, kinds: Sequence[str]) -> dict[str, int]:
    if db is None:
        return {}
    marks = ",".join("?" * len(kinds))
    return dict(
        db.execute(
            f"SELECT asset, count(*) FROM links WHERE link IN ({marks}) GROUP BY asset",  # noqa: S608
            tuple(kinds),
        ).fetchall()
    )


def _mapping_chart(direct: dict[str, int], indirect: dict[str, int]) -> str:
    """Direct and indirect readings per asset, as pairs of bars on one scale."""
    top = max([1, *direct.values(), *indirect.values()])
    parts = []
    for i, asset in enumerate(ASSETS):
        y = i * 46 + 4
        parts.append(f"<text x=0 y={y + 22}>{asset}</text>")
        for k, (name, values, color) in enumerate(
            (("langsung", direct, "--s1"), ("tidak langsung", indirect, "--s2"))
        ):
            count = values.get(asset, 0)
            width = max(2.0, 400 * count / top) if count else 0
            line = y + k * 17
            parts.append(
                f"<g><title>{asset}, {name}: {count} berita</title>"
                f"<rect x=44 y={line} width={width:.1f} height=15 rx=4 style='fill:var({color})'/>"
                f"<text x={50 + width:.1f} y={line + 12}>{_number(count)}</text>"
                f"<rect class=hit x=44 y={line - 1} width=470 height=17 /></g>"
            )
    return (
        f"<svg viewBox='0 0 520 {len(ASSETS) * 46}' role=img aria-label='Jumlah berita per aset'>"
        + "".join(parts)
        + "</svg>"
    )


def _impact_chart(old: dict[str, Any] | None, new: dict[str, Any] | None) -> str:
    """Mean move with its 95 % interval, per horizon, for history and new data on one axis."""
    series = [
        (n, c, g) for n, c, g in (("Data Desember", "--s1", old), ("Data baru", "--s2", new)) if g is not None
    ]
    points = [(k, i, g[h]) for k, (_, _, g) in enumerate(series) for i, h in enumerate(HORIZONS) if g.get(h)]
    if not points:
        return "<p class=soft>Belum cukup data untuk menghitung interval (minimal tiga periode).</p>"
    low = min(0.0, *(p["low"] for _, _, p in points))
    high = max(0.0, *(p["high"] for _, _, p in points))
    step = next(
        s for s in (0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 5) if (high - low) / s <= 7
    )
    first, last = int(low // step), int(-(-high // step))

    def y(v: float) -> float:
        return 14 + 200 * (last * step - v) / ((last - first) * step)

    parts = []
    for k in range(first, last + 1):
        at = y(k * step)
        parts.append(
            f"<line x1=56 x2=520 y1={at:.1f} y2={at:.1f} "
            f"style='stroke:var({'--soft' if k == 0 else '--line'})'/>"
            f"<text x=50 y={at + 4:.1f} text-anchor=end>{_percent(k * step, 1)}</text>"
        )
    for i, h in enumerate(HORIZONS):
        label = f"{h} jam" if int(h) <= 24 else f"{int(h) // 24} hari"
        parts.append(f"<text x={94 + i * 76} y=236 text-anchor=middle>{label}</text>")
    for k, i, p in points:
        name, color, _ = series[k]
        x = 94 + i * 76 + (k * 16 - 8 if len(series) == 2 else 0)
        note = (
            f"{name}, {HORIZONS[i]} jam: {_percent(p['mean'])} "
            f"(interval {_percent(p['low'])} s.d. {_percent(p['high'])}), "
            f"{p['n']} dampak, {p['blocks']} periode"
        )
        parts.append(
            f"<g><title>{note}</title><line x1={x} x2={x} y1={y(p['high']):.1f} y2={y(p['low']):.1f} "
            f"stroke-width=2 style='stroke:var({color})'/>"
            f"<circle cx={x} cy={y(p['mean']):.1f} r=5 stroke-width=2 "
            f"style='fill:var({color});stroke:var(--card)'/>"
            f"<rect class=hit x={x - 8} y=10 width=16 height=208 /></g>"
        )
    legend = _legend([(n, f"var({c})") for n, c, _ in series])
    return legend + (
        "<svg viewBox='0 0 524 244' role=img aria-label='Dampak berita per jangka waktu'>"
        + "".join(parts)
        + "</svg>"
    )


def _interval(x: dict[str, Any] | None) -> str:
    if not x:
        return "-"
    return f"{_percent(x['mean'])}<br><span class=soft>{_percent(x['low'])} s.d. {_percent(x['high'])}</span>"


def _impact_table(groups: dict[str, Any], prefix: str) -> str:
    rows = [
        [
            escape(_EVENTS.get(name.partition(":")[2], name.partition(":")[2] or name)),
            str(g["events"]),
            _interval(g["before"]),
            *(_interval(g[h]) for h in ("1", "4", "24", "72")),
        ]
        for name, g in groups.items()
        if (name.startswith(prefix) if prefix else ":" not in name)
    ]
    return _table(("Kelompok", "Dampak", "Sebelum dibaca", "1 jam", "4 jam", "24 jam", "3 hari"), rows)


def _models(section: dict[str, Any] | None) -> str:
    if not section or not section.get("n"):
        return (
            "<p class=soft>Belum ada hasil. Prediksi baru dinilai setelah jangka 4 harinya habis, "
            "dan satu blok butuh 4 hari data.</p>"
        )
    rows = [
        [
            "statistik asli (akun 4), tanpa dilatih ulang",
            _number(section["original"]["brier"], 4),
            _percent(section["original"]["ece"], 1, sign=False),
            *["-"] * 5,
        ]
    ]
    for arm, r in section["arms"].items():
        t = r["trades"]["ajaib"]
        rows.append(
            [
                escape(arm),
                _number(r["brier"], 4),
                _percent(r["ece"], 1, sign=False),
                _number(r["auc"], 3) if r["auc"] is not None else "-",
                str(t["n"]),
                _percent(t["expectancy"]),
                _number(t["profit_factor"], 2) if t["profit_factor"] else "-",
                _percent(t["drawdown"], 1, sign=False),
            ]
        )
    head = ("Model", "Brier", "ECE", "AUC", "Transaksi", "Expectancy bersih", "Profit factor", "Drawdown")
    text = _table(head, rows)
    if g := section.get("gain"):
        base = section["arms"]["statistik"]["brier"]
        text += (
            f"<p>Perbaikan Brier karena LLM: <b>{_percent(g['mean'] / base)}</b>, interval 95% "
            f"{_percent(g['low'] / base)} s.d. {_percent(g['high'] / base)}. "
            + ("Interval melewati nol, jadi belum terbukti." if g["low"] <= 0 <= g["high"] else "")
            + "</p>"
        )
    return text + (
        f"<p class=soft>{_number(section['n'])} jam-aset, {section['blocks']} blok independen, "
        f"{_when(section['from_ms'])} s.d. {_when(section['to_ms'])}. "
        "Brier dan ECE: makin kecil makin baik.</p>"
    )


def _looks(results: dict[str, Any] | None) -> str:
    looks = (results or {}).get("looks", {})
    blocks = (results or {}).get("live", {}).get("models", {}).get("blocks", 0)
    text = (
        f"<p>Blok independen terkumpul: <b>{blocks}</b>. Putusan diambil pada 6, 10, 15, 20, dan 30 blok, "
        "bukan pada tanggal tertentu.</p>"
    )
    if not looks:
        return text + "<p class=soft>Belum ada putusan. Semua angka di halaman ini masih sementara.</p>"
    number, look = list(looks.items())[-1]
    word = {"lulus": "Lulus, boleh diuji sebagai akun virtual", "gagal": "Tidak lulus"}.get(
        look["verdict"], "Belum cukup bukti"
    )
    states = {True: ("--good", "lolos"), False: ("--bad", "gagal"), None: ("--warn", "belum bisa dinilai")}
    rows = [
        [
            escape(c["name"]),
            escape(c["value"]),
            f"<span class=state><i style='background:var({states[c['ok']][0]})'></i>"
            f"{states[c['ok']][1]}</span>",
        ]
        for c in look["criteria"]
    ]
    return (
        text
        + f"<p>Putusan pada {number} blok: <b>{word}</b></p>"
        + _table(("Kriteria", "Hasil", "Status"), rows, 9)
    )


def _readings(db: sqlite3.Connection) -> str:
    rows = []
    for item_id, title, url, source, published, seen, event, relevant, stated, reason in db.execute(
        "SELECT i.id, i.title, i.url, i.source, i.published_ms, i.seen_ms, r.event_type, r.relevant, "
        "r.confidence_stated, r.reason FROM readings r JOIN items i ON i.id = r.item_id "
        "ORDER BY r.relevant DESC, r.ready_ms DESC, i.id DESC LIMIT 25"
    ).fetchall():
        effects = [
            f"{a}: {_DIRECTION[d]} {s}/3, {_LINK[k]}, {_DURATION[t]}"
            for a, k, d, s, t in db.execute(
                "SELECT asset, link, direction, strength, duration FROM links WHERE item_id = ?", (item_id,)
            )
        ]
        rows.append(
            [
                f"{_when(published or seen)}<br><span class=soft>{escape(source)}</span>",
                f"<a href='{escape(url)}' rel='noreferrer noopener' style='color:inherit'>{escape(title)}</a>"
                f"<br><span class=soft>{escape(reason)}</span>",
                _EVENTS[event] if relevant else "Tidak relevan",
                "<br>".join(effects) or "-",
                {"low": "rendah", "medium": "sedang", "high": "tinggi"}[stated],
            ]
        )
    return _table(("Terbit", "Berita dan alasan LLM", "Jenis", "Dampak", "Keyakinan LLM*"), rows, 9)


def render(
    db: sqlite3.Connection,
    history: sqlite3.Connection | None,
    results: dict[str, Any] | None,
    state: Sequence[str],
    now_ms: int,
) -> str:
    both = [d for d in (history, db) if d is not None]

    def total(sql: str) -> int:
        return sum(int(d.execute(sql).fetchone()[0] or 0) for d in both)

    items = total("SELECT count(*) FROM items")
    fit = total("SELECT count(*) FROM items WHERE stale = 0")
    read = total("SELECT count(*) FROM readings")
    relevant = total("SELECT count(*) FROM readings WHERE relevant = 1")
    direct = total("SELECT count(DISTINCT item_id) FROM links WHERE link IN ('direct', 'ecosystem')")
    named = total("SELECT count(*) FROM links WHERE origin = 'text'")
    fresh = int(db.execute("SELECT count(*) FROM items").fetchone()[0])
    tiles = (
        ("Berita terkumpul", _number(items), f"{_number(fresh)} dari pengamatan baru"),
        (
            "Sudah dibaca LLM",
            _percent(read / fit if fit else None, 0, sign=False),
            f"{_number(read)} dari {_number(fit)}",
        ),
        ("Relevan", _number(relevant), "bisa menggerakkan lima aset"),
        ("Dampak langsung", _number(direct), "berita tentang aset tertentu"),
        ("Disebut, tanpa dampak", _number(named), "aset disebut, tidak dinilai berdampak"),
    )

    def add(kinds: Sequence[str]) -> dict[str, int]:
        counts = [_counts(d, kinds) for d in both]
        return {a: sum(c.get(a, 0) for c in counts) for a in ASSETS}

    mapping = _mapping_chart(add(("direct", "ecosystem")), add(("via_btc", "via_market")))
    events: dict[str, int] = {}
    for d in both:
        for name, count in d.execute(
            "SELECT event_type, count(*) FROM readings WHERE relevant = 1 GROUP BY 1"
        ):
            events[name] = events.get(name, 0) + count
    kinds = _table(
        ("Jenis peristiwa", "Berita relevan"),
        [[_EVENTS[n], _number(c)] for n, c in sorted(events.items(), key=lambda x: -x[1])],
    )
    old = (results or {}).get("history", {})
    new = (results or {}).get("live", {})
    past, recent = old.get("impact", {}), new.get("impact", {})
    december = _models(old.get("models"))
    if not old.get("models", {}).get("n"):
        december = (
            "<p class=soft>Tidak bisa dibandingkan: datanya terlalu pendek untuk memisahkan data latih dan "
            "data uji. Data ini tetap dipakai untuk melatih model.</p>"
        )
    computed = f"Dihitung {_when(results['generated_ms'])} WIB." if results else "Belum dihitung."
    cards = "".join(
        f"<div class=card><span class=soft>{n}</span><b>{v}</b><span class=soft>{t}</span></div>"
        for n, v, t in tiles
    )
    return f"""<!DOCTYPE html>
<html lang=id><head><meta charset=utf-8><meta name=viewport content="width=device-width,initial-scale=1">
<meta http-equiv=refresh content=300><title>Pengamat LLM</title><style>{_CSS}</style></head><body><main>
<h1>Pengamat LLM</h1>
<p class=soft>Hanya mengamati. Tidak memengaruhi akun virtual dan tidak bertransaksi.
Diperbarui {_when(now_ms)} WIB.</p>
<div class=tiles>{cards}</div>
<section class=card><h2>Putusan</h2>{_looks(results)}</section>
<div class=two>
<section class=card><h2>Pemetaan lima aset</h2>
{_legend([("Langsung", "var(--s1)"), ("Lewat BTC atau pasar", "var(--s2)")])}{mapping}</section>
<section class=card><h2>Harga setelah berita dibaca</h2>
<p class=soft>Pergerakan searah pernyataan LLM, setelah arah pasar dikurangkan. Garis: interval 95%.
Garis yang melewati nol berarti belum terbukti.</p>
{_impact_chart(past.get("semua"), recent.get("semua"))}</section>
</div>
<section class=card><h2>Model dengan dan tanpa LLM: data baru</h2>
<p class=soft>Inilah pengujian sebenarnya: model hanya belajar dari data sebelum setiap blok. {computed}</p>
{_models(new.get("models"))}</section>
<section class=card><h2>Model dengan dan tanpa LLM: data Desember</h2>
<p class=soft>Eksplorasi saja. Tidak dipakai untuk putusan.</p>{december}</section>
<section class=card><h2>Dampak per aset, data Desember</h2>
{_impact_table(past, "")}{_impact_table(past, "aset:")}</section>
<section class=card><h2>Dampak per jenis berita, data Desember</h2>{_impact_table(past, "jenis:")}</section>
<section class=card><h2>Dampak, data baru</h2>{_impact_table(recent, "")}{_impact_table(recent, "aset:")}
{_impact_table(recent, "jenis:")}</section>
<section class=card><h2>Jenis peristiwa</h2>{kinds}</section>
<section class=card><h2>Bacaan LLM terbaru</h2>{_readings(db)}
<p class=soft>*Keyakinan adalah pernyataan LLM tentang kejelasan teks, bukan peluang berhasil.
Tidak dipakai model.</p>
</section>
<section class=card><h2>Kesehatan pengumpulan</h2><p>{"<br>".join(escape(x) for x in state)}</p></section>
</main></body></html>"""
