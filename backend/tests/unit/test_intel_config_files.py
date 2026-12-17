"""The shipped config/feeds.yaml and config/asset_aliases.yaml, and app/intel/config.py."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app.core.config import IntelSettings
from app.intel.config import IntelConfig, load_intel_config
from app.schemas.feeds import AliasesFile, FeedsFile, load_aliases, load_feeds


def _config_dir() -> Path:
    here = Path(__file__).resolve()
    # Repository checkout (<repo>/config), else the container layout (/app/config).
    candidates = [here.parents[3] / "config", here.parents[2] / "config"]
    return next((path for path in candidates if (path / "feeds.yaml").is_file()), candidates[0])


CONFIG = _config_dir()
FEEDS = CONFIG / "feeds.yaml"
ALIASES = CONFIG / "asset_aliases.yaml"

S6_CODES = {
    "fed_press_all",
    "fed_monetary",
    "sec_press",
    "bi_press",
    "coindesk",
    "coindesk_fb",
    "cointelegraph",
    "decrypt",
    "dlnews",
    "protos",
    "cryptobriefing",
    "rekt",
}
M9_CODES = {
    "sec_litigation",
    "cftc_general",
    "cftc_enforcement",
    "bls_cpi",
    "bls_latest",
    "ecb_press",
    "bis_press",
    "ojk_press",
    "cnbc_top",
    "cnbc_economy",
    "bbc_business",
    "aljazeera",
    "bloomberg_markets",
    "wsj_markets",
    "marketwatch",
    "ft_home",
    "cnbcindonesia_market",
    "antara_finansial",
    "newsbtc",
    "theblock",
    "bitcoinmagazine",
    "cryptoslate",
    "blockworks",
    "beincrypto_id",
    "cointelegraph_id",
    "blockchainmedia_id",
}
REJECTED = ("reddit", "cryptopanic", "coinmarketcap", "news.google", "googlenews", "ofac")
AMBIGUOUS = {
    "sol",
    "link",
    "near",
    "one",
    "dot",
    "uni",
    "ton",
    "ada",
    "avalanche",
    "stellar",
    "cosmos",
    "ripple",
}
EXCHANGES = {"binance", "indodax", "ajaib", "tether", "coinbase", "okx", "bybit", "kraken"}


@pytest.fixture(scope="module")
def feeds() -> FeedsFile:
    return load_feeds(FEEDS)


@pytest.fixture(scope="module")
def aliases() -> AliasesFile:
    return load_aliases(ALIASES)


def test_enabled_sources_are_https(feeds: FeedsFile) -> None:
    enabled = feeds.enabled_sources()
    assert enabled
    for source in enabled:
        assert urlsplit(source.url).scheme == "https", source.code
        assert urlsplit(source.url).hostname, source.code


def test_s6_sources_present_and_enabled(feeds: FeedsFile) -> None:
    by_code = {source.code: source for source in feeds.sources}
    assert {code for code, source in by_code.items() if source.enabled} == S6_CODES
    assert by_code["bi_press"].kind == "html"
    assert by_code["bi_press"].parser == "bi_html"
    assert by_code["coindesk_fb"].owner_group == by_code["coindesk"].owner_group
    assert {by_code[code].tier for code in ("fed_press_all", "fed_monetary", "sec_press", "bi_press")} == {
        "official"
    }
    gdelt = {query.code: query for query in feeds.gdelt_queries}
    assert gdelt["gdelt_crypto"].enabled
    assert (
        gdelt["gdelt_crypto"].query
        == "(bitcoin OR ethereum OR crypto OR cryptocurrency OR stablecoin OR tether)"
    )
    assert (gdelt["gdelt_crypto"].timespan, gdelt["gdelt_crypto"].max_records) == ("20min", 75)


def test_m9_sources_present_and_disabled(feeds: FeedsFile) -> None:
    by_code = {source.code: source for source in feeds.sources}
    assert set(by_code) == S6_CODES | M9_CODES
    assert not any(by_code[code].enabled for code in M9_CODES)
    assert [query.code for query in feeds.gdelt_queries if not query.enabled] == [
        "gdelt_geopolitics",
        "gdelt_indonesia",
    ]
    # Every M9 entry carries the "# M9" marker in the file.
    text = FEEDS.read_text(encoding="utf-8")
    for code in M9_CODES | {"gdelt_geopolitics", "gdelt_indonesia"}:
        assert re.search(rf"code: {code}\s+# M9", text), code


def test_no_rejected_source(feeds: FeedsFile) -> None:
    for source in feeds.sources:
        haystack = f"{source.code} {source.url} {source.owner_group}".lower()
        assert not any(word in haystack for word in REJECTED), source.code


def test_aliases(aliases: AliasesFile) -> None:
    assert {"BTC", "ETH", "SOL", "BNB", "XRP"} <= set(aliases.assets)
    assert 22 <= len(aliases.assets) <= 30
    assert set(aliases.exchanges) == EXCHANGES
    assert all(aliases.exchanges.values())
    names = {" ".join(name.lower().split()) for names in aliases.assets.values() for name in names}
    assert not names & AMBIGUOUS
    assert "bitcoin" in names
    assert "solana" in names
    terms = {term.lower() for term in aliases.crypto_terms}
    assert {"crypto", "cryptocurrency", "stablecoin", "kripto", "aset kripto"} <= terms
    assert not terms & {"token", "wallet", "mining", "airdrop"}


def test_load_intel_config() -> None:
    config = load_intel_config(IntelSettings(feeds_file=FEEDS, aliases_file=ALIASES))
    assert isinstance(config, IntelConfig)
    assert {source.code for source in config.feeds.enabled_sources()} == S6_CODES
    assert "BTC" in config.aliases.assets


def test_load_intel_config_rejects_unknown_user_exchange() -> None:
    settings = IntelSettings(feeds_file=FEEDS, aliases_file=ALIASES, user_exchanges="ajaib,tokocrypto")
    with pytest.raises(ValueError, match="tokocrypto"):
        load_intel_config(settings)


def test_load_intel_config_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        load_intel_config(IntelSettings(feeds_file=tmp_path / "missing.yaml", aliases_file=ALIASES))
