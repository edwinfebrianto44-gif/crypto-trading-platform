from __future__ import annotations

import ast
import json
import math
import random
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.llm.gemini import GeminiClient
from app.observer import analysis, evaluate, service
from app.observer.baseline import KEPT, Bar, Baseline, features, outcome
from app.observer.dashboard import render
from app.observer.features import HOUR_MS, Effect, first_of_cluster, llm_features
from app.observer.history import History
from app.observer.store import effects, open_db, valid_days
from app.paper.accounts import AJAIB_COSTS
from app.schemas.feeds import load_aliases
from app.virtual import active

APP = Path(active.__file__).parents[1]
NOW = 1_800_000_000.0
DAY = 24 * HOUR_MS
MODEL = Baseline.load()


def imports(path: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found |= {node.module, *(f"{node.module}.{a.name}" for a in node.names)}
    return found


def test_observer_and_trading_code_do_not_know_each_other() -> None:
    for path in (APP / "observer").glob("*.py"):
        for name in imports(path):
            assert not name.startswith(("app.virtual", "app.trading", "app.paper", "app.connectors")), path
    for path in APP.rglob("*.py"):
        if "observer" not in path.parts:
            assert not any(n.startswith("app.observer") for n in imports(path)), path


def test_baseline_equals_the_model_of_account_4() -> None:
    rng = random.Random(1)
    price, bars, hours = 100.0, [], []
    for i in range(2000):
        new = price * math.exp(rng.gauss(0, 0.01))
        high, low, volume = max(price, new) * 1.002, min(price, new) * 0.998, rng.uniform(1, 9)
        bars.append(Bar(i * HOUR_MS, price, high, low, new, volume))
        hours.append(active.Hour(i * HOUR_MS, high, low, new, volume))
        price = new
    mine, theirs = features(bars, 0.01), active.features(hours, 0.01)
    assert mine == pytest.approx(theirs)
    account = active.Model.load(Path(analysis.__file__).with_name("baseline.json"))
    p, expected = account.evaluate(theirs)
    assert 1 / (1 + math.exp(-MODEL.score(mine))) == pytest.approx(p)
    assert MODEL.expected(p) == pytest.approx(expected)
    c = AJAIB_COSTS
    kept = (1 - c.slippage) * (1 - c.fee - c.sell_tax) / ((1 + c.slippage) * (1 + c.fee))
    assert KEPT["ajaib"] == pytest.approx(float(kept))


def test_outcome_counts_the_stop_when_one_candle_touches_both() -> None:
    flat = Bar(0, 100, 101, 99, 100, 1)
    assert outcome(MODEL, [flat, Bar(1, 100, 106, 96, 100, 1)], 0) == (0.97, False, 1)
    assert outcome(MODEL, [flat, Bar(1, 100, 106, 99, 100, 1)], 0) == (1.05, True, 1)
    assert outcome(MODEL, [flat] * 95, 0) is None
    assert outcome(MODEL, [flat] * 96, 0) == (1.0, False, 95)


def reading(**changes: Any) -> dict[str, Any]:
    return {
        "id": 1,
        "relevant": True,
        "event_type": "monetary_policy",
        "novelty": "new",
        "market_direction": "neutral",
        "market_strength": 0,
        "market_duration": "unclear",
        "assets": [],
        "confidence": "medium",
        "reason": "x",
    } | changes


def effect(symbol: str, **changes: Any) -> dict[str, Any]:
    return {
        "symbol": symbol,
        "link": "direct",
        "direction": "positive",
        "strength": 2,
        "duration": "one_day",
    } | changes


def link_kinds(text: str, **changes: Any) -> dict[str, tuple[str, str]]:
    found = analysis.links(analysis.Reading.model_validate(reading(**changes)), text)
    return {k.asset: (k.link, k.origin) for k in found}


def test_links_reach_all_assets_through_btc_and_the_market() -> None:
    assert link_kinds("Fed raises rates", market_direction="negative", market_strength=2) == dict.fromkeys(
        analysis.ASSETS, ("via_market", "derived")
    )
    through_btc = link_kinds("Bitcoin ETF inflows", assets=[effect("BTC")])
    assert through_btc["BTC"] == ("direct", "llm+text")
    assert through_btc["SOL"] == ("via_btc", "derived")
    # Another asset's news stays with that asset; a link the text does not name is marked.
    assert link_kinds("Lido changes fees", assets=[effect("ETH", link="ecosystem")]) == {
        "ETH": ("ecosystem", "llm")
    }
    assert link_kinds("Solana phone sale", relevant=False) == {"SOL": ("mention", "text")}


def test_names_are_found_and_boilerplate_is_not_crypto_news() -> None:
    assert analysis.mentioned("XRP and Ether fall; BNB Chain, solana up") == ("ETH", "BNB", "XRP", "SOL")
    assert analysis.mentioned("A ripple effect; whether sol or eth; ETHOS") == ()
    text = "Read this story on Crypto Briefing . Summaries, ticker tags and the full news feed are in the app"
    assert analysis.clean(text) == ""


def eff(ready: int, at: int = 0, **changes: Any) -> Effect:
    values: dict[str, Any] = {
        "cluster": 1,
        "asset": "BTC",
        "link": "direct",
        "sign": 1,
        "strength": 3,
        "duration": "one_day",
        "novelty": "new",
        "event_type": "other",
    }
    return Effect(**(values | changes), at_ms=at, ready_ms=ready)


def test_features_never_use_a_reading_before_it_was_ready() -> None:
    assert llm_features([eff(ready=HOUR_MS + 1)], HOUR_MS) == [0, 0, 0, 0]
    direct, indirect, fresh, count = llm_features([eff(ready=1)], 24 * HOUR_MS)
    assert (direct, indirect) == (0.5, 0)
    assert fresh == pytest.approx(0.5**4)
    assert count == pytest.approx(math.log(2))
    assert llm_features([eff(ready=1, novelty="recap")], HOUR_MS)[0] == 0
    assert (
        len(first_of_cluster([eff(5), eff(3), eff(4, asset="ETH"), eff(4, link="mention", cluster=2)])) == 2
    )


def test_observations_cannot_be_changed(tmp_path: Path) -> None:
    db = open_db(tmp_path / "o.sqlite3")
    db.execute("INSERT INTO ticks VALUES (1, 1, 1, 0)")
    for sql in ("UPDATE ticks SET feeds_ok = 0", "DELETE FROM ticks"):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            db.execute(sql)
    assert valid_days({h * HOUR_MS for h in range(19)}) == 0
    assert valid_days({h * HOUR_MS for h in range(20)}) == 1


def test_a_changed_protocol_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db = open_db(tmp_path / "o.sqlite3")
    service.lock(db, 1)
    service.lock(db, 2)
    monkeypatch.setattr(service, "protocol_hash", lambda: "other")
    with pytest.raises(service.ProtocolError):
        service.lock(db, 3)


class Web:
    """Feeds and Gemini in one fake; ``answer`` builds Gemini's reply from the items it was sent."""

    def __init__(self) -> None:
        self.asked: list[list[dict[str, Any]]] = []
        self.answer: Any = lambda items: [reading(id=i["id"], assets=[effect("BTC")]) for i in items]
        self.titles = ["Bitcoin <b>ETF</b> inflows rise", "Old story"]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if "generativelanguage" in request.url.host:
            items = json.loads(json.loads(request.content)["contents"][0]["parts"][0]["text"])
            self.asked.append(items)
            answer = self.answer(items)
            if isinstance(answer, int):
                return httpx.Response(answer, json={"error": {"message": "busy"}})
            text = json.dumps({"items": answer})
            return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})
        if request.url.path.endswith("/rss") and "cointelegraph" in request.url.host:
            dates = ("Fri, 15 Jan 2027 07:00:00 GMT", "Mon, 04 Jan 2027 07:00:00 GMT")
            entries = "".join(
                f"<item><title><![CDATA[{t}]]></title><link>https://x.test/{i}</link><pubDate>{d}</pubDate></item>"
                for i, (t, d) in enumerate(zip(self.titles, dates, strict=True))
            )
            return httpx.Response(200, text=f"<rss><channel>{entries}</channel></rss>")
        return httpx.Response(200, text="<rss><channel></channel></rss>")


def observer(path: Path, web: Web, http: httpx.AsyncClient, kind: type = service.Observer) -> Any:
    gemini = GeminiClient(
        http, api_key=SecretStr("k"), model=analysis.MODEL, timeout_s=5, max_output_tokens=100
    )
    return kind(open_db(path), http, gemini, load_aliases(service.ALIASES), now=lambda: NOW, call_gap_s=0)


async def test_collects_reads_and_shows_a_story(tmp_path: Path) -> None:
    web = Web()
    async with httpx.AsyncClient(transport=httpx.MockTransport(web)) as http:
        o = observer(tmp_path / "o.sqlite3", web, http)
        assert await o.collect() == 2
        assert await o.collect() == 0
        assert await o.read() == 1  # the old story is stored, not read
        assert await o.read() == 0
    (only,) = web.asked
    assert set(only[0]) == {"id", "title", "summary"}
    found = effects(o._db)
    assert {e.asset: e.link for e in found}["BTC"] == "direct"
    assert {e.ready_ms for e in found} == {int(NOW * 1000)}
    page = render(o._db, None, None, service.health(o._db, int(NOW * 1000)), int(NOW * 1000))
    assert "Bitcoin ETF inflows rise" in page
    assert "Belum ada putusan" in page


async def test_an_outage_keeps_the_news_waiting_and_a_bad_answer_is_dropped(tmp_path: Path) -> None:
    web = Web()
    async with httpx.AsyncClient(transport=httpx.MockTransport(web)) as http:
        o = observer(tmp_path / "o.sqlite3", web, http)
        clock = [NOW]
        o._now = lambda: clock[0]
        await o.collect()
        web.answer = lambda items: 503
        for _ in range(5):
            clock[0] += 600
            assert await o.read() == 0
        assert o._db.execute("SELECT count(*) FROM attempts").fetchone() == (0,)
        web.answer = lambda items: [reading(id=items[0]["id"], market_strength=9)]
        for _ in range(5):
            clock[0] += 600
            assert await o.read() == 0
        assert o._db.execute("SELECT count(*) FROM attempts").fetchone() == (service.MAX_ATTEMPTS,)
        assert o._db.execute("SELECT count(*) FROM readings").fetchone() == (0,)


async def test_history_uses_the_original_clock(tmp_path: Path) -> None:
    web = Web()
    row = {
        "url": "https://x.test/9",
        "title": "Bitcoin falls",
        "summary": "",
        "source": "old",
        "tier": "major",
    }
    row |= {"published": "2026-12-20T10:00:00+00:00", "seen": "2026-12-20T10:05:00+00:00"}
    lines = [json.dumps(row), json.dumps({"up": "2026-12-20T10:30:00+00:00"})]
    async with httpx.AsyncClient(transport=httpx.MockTransport(web)) as http:
        o = observer(tmp_path / "h.sqlite3", web, http, History)
        assert o.load(lines) == 1
        assert await o.read_all(3) == 1
    ready, seen = o._db.execute(
        "SELECT ready_ms, seen_ms FROM readings JOIN items ON id = item_id"
    ).fetchone()
    assert ready - seen == 600_000
    assert o._db.execute("SELECT ts_ms % 3600000 FROM ticks").fetchall() == [(0,)]


def test_student_quantiles_and_block_interval() -> None:
    assert evaluate.t_quantile(0.975, 5) == pytest.approx(2.5706, abs=1e-3)
    assert evaluate.t_quantile(0.99, 9) == pytest.approx(2.8214, abs=1e-3)
    assert evaluate.t_quantile(0.975, 1000) == pytest.approx(1.9623, abs=1e-3)
    # Repeating values inside a block must not make the interval narrower.
    one = evaluate.interval([(b, v) for b, v in enumerate((1.0, 2.0, 3.0, 4.0))])
    many = evaluate.interval([(b, v) for b, v in enumerate((1.0, 2.0, 3.0, 4.0)) for _ in range(50)])
    assert one is not None
    assert many is not None
    assert (one.low, one.high) == pytest.approx((many.low, many.high))
    assert evaluate.interval([(1, 1.0), (2, 1.0)]) is None


def test_ranking_and_calibration() -> None:
    assert evaluate.ranking([(0.1, False), (0.2, False), (0.8, True)]) == 1
    assert evaluate.ranking([(0.5, False), (0.5, True)]) == 0.5
    assert evaluate.calibration([(0.0, False), (1.0, True)] * 10) == 0


def synthetic(strength: float, blocks: int = 12, seed: int = 3) -> tuple[list[evaluate.Row], int]:
    """Hourly rows in which the first LLM feature moves the true chance by ``strength`` log-odds."""
    rng = random.Random(seed)
    start = 100 * DAY
    rows = []
    for hour in range(-14 * 24, blocks * 96, 4):
        for asset in analysis.ASSETS:
            score, news = rng.gauss(-0.6, 0.5), rng.gauss(0, 1)
            chance = 1 / (1 + math.exp(-(score + strength * news)))
            won = rng.random() < chance
            at = start + hour * HOUR_MS
            extra = [news, *(rng.gauss(0, 1) for _ in range(7))]
            exit_ms = at + 48 * HOUR_MS
            rows.append(evaluate.Row(asset, at, score, extra, won, 1.05 if won else 0.97, exit_ms, hour >= 0))
    return rows, start


def test_a_real_signal_is_found_and_noise_is_not(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evaluate, "BLOCK_MIN_HOURS", 12)
    for strength, found in ((0.8, True), (0.0, False)):
        rows, start = synthetic(strength)
        evaluate.predict_live(rows, start)
        live = evaluate.compare([r for r in rows if r.live], start, MODEL, evaluate.LOOK_ALPHA)
        assert live["blocks"] == 12
        assert (live["gain"]["low"] > 0) is found
        assert live["arms"]["statistik"]["trades"]["ajaib"]["n"] > 0


def test_a_live_block_never_trains_on_later_results() -> None:
    rows, start = synthetic(0.8, blocks=3)
    evaluate.predict_live(rows, start)
    before = [r.predicted["statistik+LLM"] for r in rows if r.live and r.at_ms < start + 4 * DAY]
    for r in rows:
        r.predicted.clear()
        if r.at_ms + 4 * DAY > start:
            r.won = not r.won
    evaluate.predict_live(rows, start)
    after = [r.predicted["statistik+LLM"] for r in rows if r.live and r.at_ms < start + 4 * DAY]
    assert before == after


def test_impact_measures_from_the_reading_and_removes_the_market() -> None:
    step = evaluate.FIVE_MS
    count = 20 * 288
    prices = {a: [Bar(i * step, 100.0, 100, 100, 100, 1) for i in range(count)] for a in analysis.ASSETS}
    ready = [d * DAY + 7 * HOUR_MS for d in range(20)]
    eth = [100.0] * count
    for at in ready:  # one hour after each reading ETH is 1 % higher, and stays there
        for i in range(at // step + 12, count):
            eth[i] *= 1.01
    prices["ETH"] = [Bar(i * step, p, p, p, p, 1) for i, p in enumerate(eth)]
    found = [eff(ready=at, at=at - 60_000, asset="ETH", cluster=n) for n, at in enumerate(ready)]
    result = evaluate.impact(found, prices, 0, count * step)["semua"]
    assert result["1"]["mean"] == pytest.approx(0.01 * 23 / 24, rel=0.05)
    assert result["1"]["low"] > 0
    assert abs(result["24"]["mean"]) < 1e-3  # every day has the same news: nothing beyond the drift
    assert abs(result["before"]["mean"]) < 1e-9


def test_verdict_needs_every_criterion_and_can_stop_early() -> None:
    live: dict[str, Any] = {"arms": {"statistik": {"brier": 0.2}}, "gain": {"high": 0.001}}
    passed: list[dict[str, Any]] = [{"ok": True}]
    open_: list[dict[str, Any]] = [*passed, {"ok": None}]
    assert evaluate.verdict(passed, live, 6) == "lulus"
    assert evaluate.verdict(open_, live, 6) == "lanjut"
    assert evaluate.verdict(open_, live, 10) == "gagal"  # even the upper bound is too small to matter
    live["gain"] = {"high": 0.01}
    assert evaluate.verdict(open_, live, 10) == "lanjut"
    assert evaluate.verdict(open_, live, 30) == "gagal"


def test_recent_hours_wait_until_their_time_is_over() -> None:
    """A quick stop is known early; counting it before the slow results are known would bias the sample."""
    count = 1700
    bars = [Bar(i * HOUR_MS, 100, 100.5, 99.5, 100 + i % 2 / 10, 1) for i in range(count)]
    bars[-3] = Bar(bars[-3].open_ms, 100, 100, 90, 95, 1)
    data = evaluate.Data(0, {b.open_ms for b in bars}, [], [], {})
    rows = evaluate.build(data, dict.fromkeys(analysis.ASSETS, bars), MODEL, {})
    assert max(r.at_ms for r in rows) == (count - 96) * HOUR_MS
    assert min(r.at_ms for r in rows) == 1500 * HOUR_MS
