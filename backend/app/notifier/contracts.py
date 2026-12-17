"""JSON data contracts between packages (SPEC M4-M11 §D.2).

Producers (risk, opportunity, news, community, orchestrator) put these dictionaries into
``NotificationRequest.data`` or hand them to templates; templates only read them. Conventions (§D.1):

- money, prices and quantities: decimal strings (``"1500000000.00"``), never floats; ``*_idr`` keys are IDR;
- ratios: floats (``0.25`` = 25%);
- percentages: floats in percent (``-4.2`` = -4.2%) with keys ending in ``_pct``;
  ``ScenarioData.pct_from_price`` is also in percent;
- times: ISO 8601 strings with a time zone (``"2026-12-19T00:00:00+00:00"``); calendar dates
  (``report_date``) as ``YYYY-MM-DD`` of the WIB day.

Every key is required; a value that can be unknown is typed ``... | None`` and the template prints
"belum tersedia" for it. The only exceptions are the few keys typed ``NotRequired``: extras that only some
producers add (templates read them with ``.get``).
"""

# No ``from __future__ import annotations`` here: with string annotations (PEP 563) TypedDict cannot see
# ``NotRequired`` when the class is created, so every key would stay required.
from typing import Any, Literal, NotRequired, TypedDict


class PriceRef(TypedDict):
    """One price reference, e.g. ``IDX`` (Indodax) or ``BUSD`` (Binance USDT x USDT/IDR)."""

    ref: str
    price_idr: str
    age_s: int
    stale: bool


class CheckItem(TypedDict):
    """One evidence check of an opportunity (template A); ``passed`` None: not known yet."""

    code: str
    passed: bool | None
    value: str | None
    text: str


class RiskCheckData(TypedDict):
    """One of the 10 risk questions (risk_rules v1)."""

    number: int
    code: str
    answer: Literal["yes", "no", "unknown"]
    evidence: dict[str, Any]


class ScenarioData(TypedDict):
    """One cut-loss scenario (scenario_rules v1)."""

    name: Literal["normal", "bearish", "severe", "recovery"]
    price_idr: str | None
    pct_from_price: float | None
    pnl_after_exit_idr: str | None
    drawdown_pct: float | None
    portfolio_share_pct: float | None
    distance_atr: float | None
    source: dict[str, Any]
    note: str | None


class RiskAlertData(TypedDict):
    """Template B (``risk_level_changed``) and the risk section of ``/detail``."""

    portfolio: str
    asset: str
    level: str
    previous_level: str | None
    evaluated_at: str
    rules_version: int
    quantity: str | None
    cost_basis_idr: str | None
    avg_cost_idr: str | None
    prices: list[PriceRef]
    idx_vs_busd_pct: float | None
    unrealized_idr: str | None
    unrealized_pct: float | None
    exit_pnl_idr: str | None
    checklist: list[RiskCheckData]
    counts: dict[str, int]
    scenarios: list[ScenarioData]
    assumptions: dict[str, float]
    slippage_warning: bool
    verified_support: bool
    insufficient: list[str]
    # Set by the risk runner: when the current level started (reminder, /detail "sejak ...").
    level_since: NotRequired[str | None]
    # Set by the risk runner when questions could not be answered (their codes).
    unknown_questions: NotRequired[list[str]]


class OpportunityData(TypedDict):
    """Template A (``opportunity_report``)."""

    opportunity_id: str
    asset: str
    timeframe: str
    created_at: str
    expires_at: str
    prices: list[PriceRef]
    idx_vs_busd_pct: float | None
    setup: dict[str, Any]
    checks: list[CheckItem]
    checks_passed: int
    checks_known: int
    watch_zone_low_idr: str
    watch_zone_high_idr: str
    invalidation_idr: str
    reference_levels: list[dict[str, str]]
    costs: dict[str, Any]
    break_even_idr: str
    chase_limit_idr: str
    stats: dict[str, Any] | None
    grade: Literal["A", "B", "C", "D"]


class NewsAlertData(TypedDict):
    """Template D (``news_critical``) and the short ``news_important`` line."""

    item_id: int
    cluster_id: int
    title: str
    url: str
    sources: list[dict[str, Any]]
    published_at: str | None
    first_seen_at: str
    assets: list[str]
    exchanges: list[str]
    impact: str
    reason: dict[str, Any]
    confirmed: bool
    reaction: dict[str, Any] | None
    related_positions: list[dict[str, str]]
    assessed_by: str


class MarketMoveData(TypedDict):
    """``market_move``: confirmed market alerts of one asset and direction."""

    asset: str
    direction: str
    held: bool
    members: list[dict[str, Any]]
    # On an escalation: the severity of the legacy gate or the orchestrator's level rank ("naik dari").
    escalated_from: NotRequired[str | int | None]


class HeldEntry(TypedDict):
    """One held item listed in a digest (``DigestData.full``/``short``) or in the P1 catch-up."""

    kind: str
    data: dict[str, Any]
    requested_at: str | None


class DigestData(TypedDict):
    """``digest``: held P2 items, the first ones in full, the rest as one line each (``HeldEntry`` shape;
    producers may add keys such as ``id`` or ``priority``)."""

    since: str
    until: str
    full: list[dict[str, Any]]
    short: list[dict[str, Any]]
    remaining: int


class CatchupData(TypedDict):
    """``p1_catchup``: held P1 items released when the hourly budget frees up."""

    items: list[HeldEntry]
    remaining: int
    max_per_hour: int


class PortfolioReportData(TypedDict):
    """Report C (``report_portfolio_daily``)."""

    report_date: str
    generated_at: str
    portfolio: str
    totals: dict[str, Any]
    assets: list[dict[str, Any]]
    market: dict[str, Any]
    news: dict[str, Any]
    setups_unvalidated_24h: int | None
    light_signals_24h: dict[str, int | None]
    paper_7d: dict[str, Any] | None
    assumptions: dict[str, Any]


class DetailContext(TypedDict):
    """Sections of ``/detail <ASET>`` after the position lines."""

    risk: RiskAlertData | None
    technical: dict[str, Any] | None
    news: list[dict[str, Any]]


class WatchlistReplyData(TypedDict):
    """``reply_watchlist`` (``/watchlist``)."""

    action: Literal["list", "added", "confirm_remove", "removed", "problem"]
    entries: list[dict[str, Any]]
    asset: str | None
    reason: str | None


class SamplesReplyData(TypedDict):
    """``reply_samples`` (``/contoh``): counts per shadow kind, or the newest sample of one alias."""

    days: int
    counts: dict[str, int]
    alias: str | None
    sample: dict[str, Any] | None
