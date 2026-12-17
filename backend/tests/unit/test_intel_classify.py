"""Rules v1 classifier (SPEC §B.1 step 4): golden headline table in English and Indonesian."""

from __future__ import annotations

import pytest

from app.intel.classify import CATEGORIES, IMPACTS, RULES_VERSION, SENTIMENTS, Assessment, assess
from app.schemas.feeds import NEWS_CATEGORIES, AliasesFile

ALIASES = AliasesFile.model_validate(
    {
        "assets": {
            "BTC": ["bitcoin"],
            "ETH": ["ethereum", "ether"],
            "SOL": ["solana"],
            "USDT": ["tether"],
            "XRP": ["ripple"],
            "DOGE": ["dogecoin"],
            "LINK": ["chainlink"],
        },
        "exchanges": {
            "binance": ["binance"],
            "indodax": ["indodax"],
            "ajaib": ["ajaib"],
            "tether": ["tether"],
            "coinbase": ["coinbase"],
            "kraken": ["kraken"],
        },
        "crypto_terms": ["crypto", "kripto", "aset kripto", "stablecoin", "blockchain", "defi"],
    }
)
FOCUS = frozenset({"BTC", "ETH", "SOL"})

# (title, lang, verification, tier, categories that must be present, relevant, impact, sentiment)
GOLDEN: list[tuple[str, str, str, str, set[str], bool, str, str]] = [
    # rates_central_banks
    ("Fed raises interest rates by 25 basis points", "en", "official", "official",
     {"rates_central_banks"}, True, "NEGATIVE", "negative"),
    ("Federal Reserve holds rates steady as expected", "en", "official", "official",
     {"rates_central_banks"}, True, "NEUTRAL", "neutral"),
    ("Bank Indonesia pertahankan BI-Rate di 5,75%", "id", "official", "official",
     {"rates_central_banks"}, True, "NEUTRAL", "neutral"),
    ("ECB cuts rates for third time this year", "en", "unverified", "major",
     {"rates_central_banks"}, True, "NEUTRAL", "neutral"),
    ("Fed officials turn hawkish as crypto slips", "en", "unverified", "crypto_media",
     {"rates_central_banks"}, True, "NEGATIVE", "negative"),
    # inflation_macro_data
    ("US CPI comes in hotter than expected at 3.4%", "en", "unverified", "major",
     {"inflation_macro_data"}, True, "NEGATIVE", "negative"),
    ("Inflasi naik ke 3,1% pada November", "id", "unverified", "major",
     {"inflation_macro_data"}, True, "NEGATIVE", "negative"),
    ("US jobs report: payrolls rise by 150,000", "en", "official", "official",
     {"inflation_macro_data"}, True, "NEUTRAL", "positive"),
    ("Bitcoin falls as CPI comes in hotter-than-expected", "en", "unverified", "crypto_media",
     {"inflation_macro_data", "crypto_asset_specific"}, True, "NEGATIVE", "negative"),
    # regulation_enforcement
    ("SEC sues Coinbase for operating an unregistered exchange", "en", "unverified", "crypto_media",
     {"regulation_enforcement"}, True, "NEGATIVE", "negative"),
    ("OJK menggugat pedagang aset kripto ilegal", "id", "unverified", "major",
     {"regulation_enforcement"}, True, "NEGATIVE", "negative"),
    ("CFTC charges trader in XRP manipulation scheme", "en", "unverified", "crypto_media",
     {"regulation_enforcement", "crypto_asset_specific"}, True, "NEGATIVE", "negative"),
    ("Senate passes crypto market structure bill, bringing regulatory clarity", "en", "unverified", "major",
     {"regulation_enforcement"}, True, "POSITIVE", "positive"),
    ("OJK terbitkan aturan baru, beri kejelasan regulasi aset kripto", "id", "official", "official",
     {"regulation_enforcement"}, True, "POSITIVE", "positive"),
    # exchange_operations and security_exploits, VERY_NEGATIVE and its unconfirmed UNCERTAIN
    ("Binance hacked, withdrawals halted after $400 million exploit", "en", "confirmed", "crypto_media",
     {"exchange_operations", "security_exploits"}, True, "VERY_NEGATIVE", "negative"),
    ("Binance hacked, withdrawals halted after $400 million exploit", "en", "unverified", "crypto_media",
     {"exchange_operations", "security_exploits"}, True, "UNCERTAIN", "negative"),
    ("Indodax hentikan penarikan setelah dugaan peretasan", "id", "confirmed", "crypto_media",
     {"exchange_operations", "security_exploits"}, True, "VERY_NEGATIVE", "negative"),
    ("Aplikasi kripto Ajaib dikabarkan alami gangguan penarikan", "id", "unverified", "crypto_media",
     {"exchange_operations"}, True, "UNCERTAIN", "uncertain"),
    ("Coinbase hit by outage as traffic spikes", "en", "unverified", "crypto_media",
     {"exchange_operations"}, True, "NEUTRAL", "negative"),
    ("Kraken to delist SOL in the EU", "en", "unverified", "crypto_media",
     {"exchange_operations", "crypto_asset_specific"}, True, "NEGATIVE", "negative"),
    ("Indodax resmi listing Solana (SOL)", "id", "unverified", "crypto_media",
     {"exchange_operations", "crypto_asset_specific"}, True, "POSITIVE", "positive"),
    ("Solana network suffers exploit, $20 million drained", "en", "confirmed", "crypto_media",
     {"security_exploits", "crypto_asset_specific"}, True, "VERY_NEGATIVE", "negative"),
    ("DeFi lending protocol exploited for $12 million", "en", "unverified", "crypto_media",
     {"security_exploits"}, True, "NEGATIVE", "negative"),
    ("Hackers steal patient data from hospital network", "en", "unverified", "major",
     {"security_exploits"}, False, "NEUTRAL", "negative"),
    # tether depeg and the Indonesian ban
    ("Tether's USDT depegs to $0.95 amid redemption wave", "en", "confirmed", "crypto_media",
     {"crypto_asset_specific"}, True, "VERY_NEGATIVE", "negative"),
    ("USDT briefly slips 0.3% below peg", "en", "confirmed", "crypto_media",
     {"crypto_asset_specific"}, True, "NEUTRAL", "negative"),
    ("Indonesia larang perdagangan kripto mulai 2027", "id", "official", "official",
     {"regulation_enforcement"}, True, "VERY_NEGATIVE", "negative"),
    ("Indonesia bans crypto trading, OJK says", "en", "unverified", "major",
     {"regulation_enforcement"}, True, "UNCERTAIN", "negative"),
    # geopolitics_sanctions
    ("US imposes new sanctions on crypto exchange Garantex", "en", "unverified", "major",
     {"geopolitics_sanctions"}, True, "NEGATIVE", "negative"),
    ("US imposes new sanctions on Iranian oil exports", "en", "unverified", "major",
     {"geopolitics_sanctions"}, False, "NEUTRAL", "negative"),
    ("AS umumkan tarif impor baru untuk China", "id", "unverified", "major",
     {"geopolitics_sanctions"}, False, "NEUTRAL", "neutral"),
    # etf_institutional_adoption, POSITIVE and VERY_POSITIVE
    ("Spot bitcoin ETFs record $1.2 billion inflows", "en", "unverified", "crypto_media",
     {"etf_institutional_adoption", "crypto_asset_specific"}, True, "POSITIVE", "positive"),
    ("SEC approves spot Solana ETF", "en", "official", "official",
     {"etf_institutional_adoption", "regulation_enforcement"}, True, "VERY_POSITIVE", "positive"),
    ("SEC approves spot Solana ETF", "en", "unverified", "crypto_media",
     {"etf_institutional_adoption"}, True, "UNCERTAIN", "positive"),
    ("SEC approves spot Solana ETF", "en", "confirmed", "crypto_media",
     {"etf_institutional_adoption"}, True, "POSITIVE", "positive"),
    ("SEC approves spot XRP ETF", "en", "official", "official",
     {"etf_institutional_adoption"}, True, "POSITIVE", "positive"),
    ("Bank Jepang adopsi blockchain untuk penyelesaian transaksi", "id", "unverified", "major",
     {"etf_institutional_adoption"}, True, "POSITIVE", "positive"),
    # equities_global_risk and names alone
    ("Nvidia earnings beat estimates, shares jump", "en", "unverified", "major",
     {"equities_global_risk"}, False, "NEUTRAL", "positive"),
    ("Elon Musk says AI will replace most jobs", "en", "unverified", "major",
     set(), False, "NEUTRAL", "neutral"),
    ("Elon Musk says he still owns bitcoin", "en", "unverified", "major",
     {"crypto_asset_specific"}, True, "NEUTRAL", "neutral"),
    ("Wall Street sell-off drags bitcoin lower", "en", "unverified", "major",
     {"equities_global_risk", "crypto_asset_specific"}, True, "NEUTRAL", "negative"),
    ("IHSG ditutup menguat 1,2% didorong saham perbankan", "id", "unverified", "major",
     {"equities_global_risk"}, False, "NEUTRAL", "positive"),
    # crypto_asset_specific market wraps
    ("Bitcoin price surges past $100,000 to record high", "en", "unverified", "crypto_media",
     {"crypto_asset_specific"}, True, "NEUTRAL", "positive"),
    ("Harga Bitcoin anjlok 8% dalam sehari", "id", "unverified", "crypto_media",
     {"crypto_asset_specific"}, True, "NEUTRAL", "negative"),
    ("Ethereum completes Pectra upgrade on mainnet", "en", "unverified", "crypto_media",
     {"crypto_asset_specific"}, True, "NEUTRAL", "positive"),
    # rumour words
    ("Binance reportedly plans to relist in India", "en", "unverified", "crypto_media",
     set(), True, "UNCERTAIN", "uncertain"),
    ("Kabarnya, Coinbase akan mengakuisisi platform kripto lokal", "id", "unverified", "crypto_media",
     set(), True, "UNCERTAIN", "uncertain"),
    ("Rumor: BlackRock to file for Ethereum staking ETF", "en", "confirmed", "crypto_media",
     {"etf_institutional_adoption", "crypto_asset_specific"}, True, "UNCERTAIN", "uncertain"),
    ("Bitcoin dikabarkan akan diadopsi bank sentral", "id", "unverified", "major",
     {"rates_central_banks", "crypto_asset_specific"}, True, "UNCERTAIN", "uncertain"),
    # lower-case "sol" is not Solana
    ("Peruvian sol steady against the dollar", "en", "unverified", "major",
     set(), False, "NEUTRAL", "neutral"),
]  # fmt: skip


def _assess(
    title: str,
    *,
    lang: str = "en",
    verification: str = "unverified",
    tier: str = "crypto_media",
    summary: str = "",
    focus: frozenset[str] = FOCUS,
    aliases: AliasesFile = ALIASES,
) -> Assessment:
    return assess(title, summary, lang=lang, aliases=aliases, focus_assets=focus, verification=verification,
                  tier=tier)  # fmt: skip


def test_constants() -> None:
    assert RULES_VERSION == 1
    assert CATEGORIES == NEWS_CATEGORIES
    assert len(CATEGORIES) == 9


def test_golden_table_covers_every_category_and_impact() -> None:
    assert len(GOLDEN) >= 40
    assert {row[1] for row in GOLDEN} == {"en", "id"}
    assert set().union(*(row[4] for row in GOLDEN)) == set(CATEGORIES)
    assert {row[6] for row in GOLDEN} == set(IMPACTS)
    assert {row[7] for row in GOLDEN} == set(SENTIMENTS)


@pytest.mark.parametrize(
    ("title", "lang", "verification", "tier", "categories", "relevant", "impact", "sentiment"), GOLDEN
)
def test_golden_headline(
    title: str,
    lang: str,
    verification: str,
    tier: str,
    categories: set[str],
    relevant: bool,
    impact: str,
    sentiment: str,
) -> None:
    result = _assess(title, lang=lang, verification=verification, tier=tier)
    assert categories <= set(result.categories), result
    assert result.relevant is relevant, result
    assert result.impact == impact, result
    assert result.sentiment == sentiment, result


def test_names_alone_are_not_relevant() -> None:
    for title in ("Elon Musk says Tesla will double output", "Nvidia earnings beat", "Apple shares rise"):
        result = _assess(title)
        assert not result.relevant
        assert result.impact == "NEUTRAL"
        assert "not_relevant" in result.rule_hits


@pytest.mark.parametrize(
    ("title", "assets"),
    [
        ("SOL jumps 10% as Solana activity grows", ("SOL",)),
        ("the sol rises over Bali", ()),
        ("Sol de Janeiro opens a store in Jakarta", ()),
        ("Traders pile into $sol and $ETH", ("ETH", "SOL")),
        ("WBTC supply grows on Ethereum", ("ETH",)),
        ("BTC/USDT holds above 90k", ("BTC", "USDT")),
        ("Ripple and Chainlink team up", ("LINK", "XRP")),
        ("Dogecoin rallies after Musk post", ("DOGE",)),
        ("ether ETFs see inflows", ("ETH",)),
    ],
)
def test_assets(title: str, assets: tuple[str, ...]) -> None:
    assert _assess(title).assets == assets


def test_symbol_listed_as_alias_still_needs_upper_case() -> None:
    aliases = AliasesFile.model_validate({"assets": {"SOL": ["solana", "sol"]}})
    assert _assess("sol price today", aliases=aliases).assets == ()
    assert _assess("SOL price today", aliases=aliases).assets == ("SOL",)


def test_exchanges_and_the_ambiguous_ajaib() -> None:
    assert _assess("Binance and OKX expand in Asia").exchanges == ("binance", "okx")
    assert _assess("Coinbase's new app").exchanges == ("coinbase",)
    # "ajaib" is also the word for "magic": only an exchange next to another crypto signal.
    magic = _assess("Lima cara ajaib menabung", lang="id")
    assert magic.exchanges == ()
    assert not magic.relevant
    assert _assess("Ajaib tambah lima aset kripto baru", lang="id").exchanges == ("ajaib",)


def test_confidence() -> None:
    assert _assess("Bitcoin steady", verification="confirmed").confidence == "high"
    assert _assess("Bitcoin steady", verification="official", tier="official").confidence == "high"
    assert _assess("Bitcoin steady", tier="major").confidence == "medium"
    assert _assess("Bitcoin steady", tier="crypto_media").confidence == "medium"
    assert _assess("Bitcoin steady", tier="aggregator").confidence == "low"
    assert _assess("Bitcoin reportedly steady", verification="confirmed").confidence == "low"


def test_rule_hits_name_the_rule() -> None:
    result = _assess("Binance hacked, withdrawals halted", verification="unverified")
    assert "very_negative:exchange_failure" in result.rule_hits
    assert "uncertain:unverified_very_candidate" in result.rule_hits
    assert "negative:enforcement" in _assess("SEC sues Binance").rule_hits


def test_summary_is_used() -> None:
    result = _assess("Exchange update", summary="Indodax menghentikan sementara penarikan rupiah", lang="id")
    assert result.exchanges == ("indodax",)
    assert "exchange_operations" in result.categories


def test_focus_assets_change_the_class() -> None:
    title = "Hackers exploit Ethereum bridge"
    assert _assess(title, verification="confirmed").impact == "VERY_NEGATIVE"
    assert _assess(title, verification="confirmed", focus=frozenset({"BTC"})).impact == "NEGATIVE"


def test_small_depeg_is_not_very_negative() -> None:
    assert _assess("Tether depeg: USDT trades 1.5% below $1", verification="confirmed").impact == "NEUTRAL"
    assert (
        _assess("Tether depeg: USDT trades 2,5% below $1", verification="confirmed").impact == "VERY_NEGATIVE"
    )


def test_sec_and_etf_names_are_not_an_exchange() -> None:
    # Enforcement is NEGATIVE only against an exchange or a top-20 token.
    assert _assess("Securities and Exchange Commission charges crypto influencer").impact == "NEUTRAL"
    assert _assess("SEC charges crypto exchange founder").impact == "NEGATIVE"
    assert _assess("SEC charges issuer of exchange-traded crypto fund").impact == "NEUTRAL"


def test_unknown_values_are_rejected() -> None:
    with pytest.raises(ValueError, match="verification"):
        _assess("Bitcoin", verification="maybe")
    with pytest.raises(ValueError, match="tier"):
        _assess("Bitcoin", tier="blog")
