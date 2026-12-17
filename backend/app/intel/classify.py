"""Rules v1 for news items (SPEC §B.1 step 4): categories, assets, exchanges, sentiment, relevance, impact
class and confidence from English and Indonesian keyword lexicons. Pure and deterministic; no LLM.

Matching works on whole words, case-insensitively, after intra-word hyphens become spaces ("sell-off" matches
"sell off"). A trailing ``*`` in a lexicon term matches any word ending ("surge*" matches "surges", "surged").
Asset symbols match upper-case only, so "sol" in lower case is never Solana. Negation ("tidak akan melarang")
is not detected in v1.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.schemas.feeds import NEWS_CATEGORIES, AliasesFile

RULES_VERSION = 1
CATEGORIES: tuple[str, ...] = NEWS_CATEGORIES

IMPACTS: tuple[str, ...] = ("VERY_NEGATIVE", "NEGATIVE", "NEUTRAL", "POSITIVE", "VERY_POSITIVE", "UNCERTAIN")
SENTIMENTS: tuple[str, ...] = ("negative", "neutral", "positive", "uncertain")
VERIFICATIONS: tuple[str, ...] = ("unverified", "confirmed", "official")
TIERS: tuple[str, ...] = ("official", "major", "crypto_media", "aggregator", "community")
VERIFIED: frozenset[str] = frozenset({"official", "confirmed"})

# Exchanges named in SPEC §B.1 step 4; asset_aliases.yaml may add ids and names.
DEFAULT_EXCHANGES: tuple[str, ...] = (
    "binance",
    "indodax",
    "ajaib",
    "tether",
    "coinbase",
    "okx",
    "bybit",
    "kraken",
)
# Hack, insolvency or halted withdrawals at these exchanges is a VERY_NEGATIVE candidate.
SEVERE_EXCHANGES: frozenset[str] = frozenset({"binance", "indodax", "ajaib"})
# Exchange names that are also ordinary words ("ajaib" = "magic"): kept only next to another crypto signal.
AMBIGUOUS_EXCHANGES: frozenset[str] = frozenset({"ajaib"})
# Top-20 tokens by market capitalisation (fixed list for rules v1) for the enforcement rule.
TOP_ASSETS: frozenset[str] = frozenset(
    {
        "BTC", "ETH", "USDT", "XRP", "BNB", "SOL", "USDC", "DOGE", "TRX", "ADA",
        "LINK", "AVAX", "SUI", "XLM", "TON", "HBAR", "SHIB", "BCH", "DOT", "LTC",
    }
)  # fmt: skip
# Depeg size above which a tether/USDT depeg is a VERY_NEGATIVE candidate.
DEPEG_THRESHOLD_PCT = 2.0

_CRYPTO_TERMS: tuple[str, ...] = (
    "crypto", "cryptos", "cryptocurrency", "cryptocurrencies", "kripto", "aset kripto", "mata uang kripto",
    "stablecoin*", "blockchain*", "defi", "altcoin*", "memecoin*", "web3", "nft", "nfts",
)  # fmt: skip
_EXCHANGE_WORDS: tuple[str, ...] = (
    "exchange", "exchanges", "crypto exchange", "bursa kripto", "pedagang aset kripto", "platform kripto",
    "platform perdagangan",
)  # fmt: skip
_RUMOUR_TERMS: tuple[str, ...] = (
    "reportedly", "rumor", "rumors", "rumored", "rumour", "rumours", "rumoured", "unconfirmed", "dikabarkan",
    "kabarnya", "kabar burung", "belum terkonfirmasi", "belum dikonfirmasi",
)  # fmt: skip
_SECURITY_TERMS: tuple[str, ...] = (
    "hack", "hacks", "hacked", "hacker", "hackers", "hacking", "exploit", "exploits", "exploited",
    "exploiter", "drained", "stolen", "steal", "steals", "theft", "heist", "breach", "breached", "phishing",
    "rug pull", "diretas", "peretas", "peretasan", "dibobol", "pembobolan", "eksploitasi", "dicuri",
    "pencurian", "serangan siber",
)  # fmt: skip
_INSOLVENCY_TERMS: tuple[str, ...] = (
    "insolvency", "insolvent", "bankruptcy", "bankrupt", "pailit", "bangkrut", "kebangkrutan",
)  # fmt: skip
_DEPEG_TERMS: tuple[str, ...] = (
    "depeg*", "de peg*", "loses peg", "lost peg", "loses its peg", "lost its peg", "loses dollar peg",
    "loses its dollar peg", "lost its dollar peg", "below peg", "breaks peg", "broke peg", "lepas patokan",
    "kehilangan patokan",
)  # fmt: skip
_BAN_TERMS: tuple[str, ...] = (
    "ban",
    "bans",
    "banned",
    "banning",
    "larang",
    "larangan",
    "melarang",
    "dilarang",
)
_TRADING_TERMS: tuple[str, ...] = ("trading", "trade", "perdagangan", "jual beli", "transaksi")
_INDONESIA_TERMS: tuple[str, ...] = ("indonesia", "indonesian", "ojk", "otoritas jasa keuangan", "bappebti")
_REGULATOR_TERMS: tuple[str, ...] = (
    "sec", "securities and exchange commission", "cftc", "doj", "department of justice", "justice department",
    "ojk", "otoritas jasa keuangan", "bappebti",
)  # fmt: skip
_ENFORCEMENT_TERMS: tuple[str, ...] = (
    "sue", "sues", "sued", "suing", "lawsuit", "lawsuits", "charge", "charges", "charged", "indicts",
    "indicted", "indictment", "menggugat", "gugatan", "digugat", "mendakwa", "didakwa", "dakwaan",
)  # fmt: skip
_DELIST_TERMS: tuple[str, ...] = ("delist", "delists", "delisted", "delisting", "dihapus dari daftar")
_LISTING_TERMS: tuple[str, ...] = (
    "to list", "will list", "lists", "listing", "listings", "listed on", "mencatatkan", "resmi listing",
)  # fmt: skip
_HAWKISH_TERMS: tuple[str, ...] = (
    "hotter than expected", "hotter than forecast", "rate hike", "rate hikes", "raises rates",
    "raises interest rates", "hikes rates", "hikes interest rates", "hawkish", "inflation rises",
    "inflation accelerates", "inflasi naik", "inflasi meningkat", "kenaikan suku bunga",
    "menaikkan suku bunga", "naikkan suku bunga", "suku bunga naik",
)  # fmt: skip
_SANCTION_TERMS: tuple[str, ...] = ("sanction", "sanctions", "sanctioned", "sanctioning", "sanksi", "ofac")
_SANCTION_LIFT_TERMS: tuple[str, ...] = (
    "lift", "lifts", "lifted", "lifting", "ease", "eases", "eased", "easing", "cabut", "mencabut", "dicabut",
    "pencabutan",
)  # fmt: skip
_APPROVAL_TERMS: tuple[str, ...] = (
    "approve", "approves", "approved", "approval", "approvals", "authorizes", "authorises", "authorized",
    "authorised", "greenlight*", "green light", "green lights", "disetujui", "menyetujui", "setujui",
    "persetujuan", "restu",
)  # fmt: skip
_ETF_TERMS: tuple[str, ...] = (
    "etf", "etfs", "etp", "etps", "exchange traded fund", "exchange traded funds", "exchange traded product",
    "exchange traded products",
)  # fmt: skip
_INFLOW_TERMS: tuple[str, ...] = ("inflow", "inflows", "arus masuk")
_CLARITY_TERMS: tuple[str, ...] = (
    "regulatory clarity", "legal clarity", "clear rules", "clarity act", "kejelasan regulasi",
    "kepastian regulasi", "kepastian hukum",
)  # fmt: skip
_ADOPTION_TERMS: tuple[str, ...] = (
    "adoption", "adopts", "adopted", "adopsi", "mengadopsi", "institutional adoption", "strategic reserve",
    "bitcoin reserve", "cadangan strategis", "cadangan bitcoin",
)  # fmt: skip

_CATEGORY_TERMS: dict[str, tuple[str, ...]] = {
    "rates_central_banks": (
        "fed",
        "federal reserve",
        "fomc",
        "central bank",
        "central banks",
        "interest rate",
        "interest rates",
        "rate hike",
        "rate hikes",
        "rate cut",
        "rate cuts",
        "raises rates",
        "cuts rates",
        "hikes rates",
        "holds rates",
        "monetary policy",
        "basis points",
        "hawkish",
        "dovish",
        "ecb",
        "european central bank",
        "bank of japan",
        "boj",
        "bank of england",
        "bank indonesia",
        "bi rate",
        "suku bunga",
        "bank sentral",
        "kebijakan moneter",
    ),
    "inflation_macro_data": (
        "inflation",
        "cpi",
        "consumer price index",
        "consumer prices",
        "pce",
        "ppi",
        "producer prices",
        "jobs report",
        "nonfarm payroll*",
        "payrolls",
        "unemployment",
        "jobless claims",
        "gdp",
        "retail sales",
        "recession",
        "hotter than expected",
        "cooler than expected",
        "inflasi",
        "indeks harga konsumen",
        "ihk",
        "pengangguran",
        "pertumbuhan ekonomi",
        "produk domestik bruto",
        "pdb",
        "resesi",
        "neraca perdagangan",
    ),
    "regulation_enforcement": (
        *_REGULATOR_TERMS,
        *_ENFORCEMENT_TERMS,
        *_BAN_TERMS,
        *_CLARITY_TERMS,
        "regulator",
        "regulators",
        "regulation",
        "regulations",
        "regulatory",
        "regulate",
        "regulates",
        "fined",
        "fines",
        "penalty",
        "settlement",
        "enforcement",
        "license",
        "licence",
        "licensed",
        "licensing",
        "compliance",
        "legislation",
        "crypto bill",
        "stablecoin bill",
        "market structure bill",
        "mica",
        "regulasi",
        "peraturan",
        "aturan",
        "izin",
        "denda",
        "penegakan hukum",
        "undang undang",
        "ruu",
    ),
    "geopolitics_sanctions": (
        *_SANCTION_TERMS,
        "war",
        "wars",
        "perang",
        "tariff",
        "tariffs",
        "trade war",
        "perang dagang",
        "tarif impor",
        "tarif balasan",
        "bea masuk",
        "ceasefire",
        "gencatan senjata",
        "invasion",
        "invades",
        "invaded",
        "military",
        "militer",
        "missile",
        "missiles",
        "rudal",
        "airstrike*",
        "geopolitical",
        "geopolitics",
        "geopolitik",
        "embargo",
        "conflict",
        "konflik",
        "nuclear",
        "nuklir",
    ),
    "exchange_operations": (
        *_INSOLVENCY_TERMS,
        *_DELIST_TERMS,
        *_LISTING_TERMS,
        "outage",
        "outages",
        "downtime",
        "gangguan",
        "maintenance",
        "pemeliharaan",
        "withdrawal",
        "withdrawals",
        "deposit",
        "deposits",
        "penarikan",
        "setoran",
        "suspends",
        "suspended",
        "halts",
        "halted",
        "pauses",
        "paused",
        "dihentikan",
        "menghentikan",
        "ditangguhkan",
        "proof of reserves",
    ),
    "security_exploits": _SECURITY_TERMS,
    "etf_institutional_adoption": (
        *_ETF_TERMS,
        *_INFLOW_TERMS,
        *_ADOPTION_TERMS,
        "spot etf",
        "outflow",
        "outflows",
        "arus keluar",
        "institutional",
        "institutions",
        "institusi",
        "institusional",
        "blackrock",
        "fidelity",
        "grayscale",
        "corporate treasury",
    ),
    "equities_global_risk": (
        "stock",
        "stocks",
        "stock market",
        "equities",
        "shares",
        "s&p 500",
        "s&p",
        "nasdaq",
        "dow jones",
        "wall street",
        "earnings",
        "risk off",
        "risk assets",
        "sell off",
        "selloff",
        "bond yields",
        "treasury yields",
        "yields",
        "vix",
        "nikkei",
        "hang seng",
        "ftse",
        "global markets",
        "saham",
        "ihsg",
        "bursa saham",
        "pasar saham",
        "imbal hasil",
        "obligasi",
        "pasar global",
    ),
}

_NEGATIVE_WORDS: tuple[str, ...] = (
    *_SECURITY_TERMS, *_INSOLVENCY_TERMS, *_DELIST_TERMS, *_DEPEG_TERMS, *_ENFORCEMENT_TERMS, *_BAN_TERMS,
    "crash*", "plunge*", "plummet*", "tumble*", "slump*", "sell off", "selloff", "drop", "drops", "dropped",
    "fall", "falls", "fell", "falling", "slide", "slides", "slid", "slip", "slips", "slipped", "decline*",
    "loss", "losses", "fraud", "scam*", "halt", "halts", "halted", "outflow", "outflows", "liquidat*",
    "fear*", "warn*", "weaken*", "outage", "outages", "sanction", "sanctions", "bearish", "turun", "anjlok",
    "merosot", "ambruk", "ambles", "jatuh", "melemah", "koreksi", "rugi", "kerugian", "penipuan",
    "dihentikan", "arus keluar", "likuidasi", "waspada", "sanksi", "tertekan", "gangguan",
)  # fmt: skip
_POSITIVE_WORDS: tuple[str, ...] = (
    *_APPROVAL_TERMS, *_INFLOW_TERMS, *_ADOPTION_TERMS, *_CLARITY_TERMS, "surge*", "soar*", "rally",
    "rallies", "rallied", "jump", "jumps", "jumped", "gain", "gains", "gained", "rise", "rises", "rose",
    "rising", "climb*", "record high", "all time high", "boost*", "bullish", "recover*", "rebound*",
    "upgrade*", "partnership", "beat", "beats", "naik", "melonjak", "meroket", "menguat", "reli",
    "rekor tertinggi", "pulih", "positif",
)  # fmt: skip

_INTRA_WORD_HYPHEN = re.compile(r"(?<=\w)[-\u2010\u2011](?=\w)")
_SPACES = re.compile(r"\s+")
_PERCENT = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:%|persen\b|percent\b)", re.IGNORECASE)
_SUB_DOLLAR_PRICE = re.compile(r"\$\s?0[.,](\d{1,4})\b")
# "exchange" inside these names is not a trading venue.
_NOT_A_VENUE = re.compile(
    r"securities\s+and\s+exchange\s+commission|exchange\s+traded|exchange\s+rates?|foreign\s+exchange",
    re.IGNORECASE,
)
_INDONESIA_ABBREV = re.compile(r"(?<![A-Za-z0-9])RI(?![A-Za-z0-9])")
_WITHDRAWALS_HALTED = re.compile(
    r"(?<!\w)(?:withdrawals?\s+(?:\w+\s+){0,2}(?:halted|paused|suspended|frozen|stopped)"
    r"|(?:halts?|halted|pauses?|paused|suspends?|suspended|freezes?|froze|stops?|stopped)\s+(?:\w+\s+){0,2}"
    r"withdrawals?"
    r"|penarikan\s+(?:\w+\s+){0,2}(?:dihentikan|ditangguhkan|dibekukan)"
    r"|(?:hentikan|menghentikan|tangguhkan|menangguhkan|bekukan|membekukan)\s+(?:\w+\s+){0,2}penarikan)(?!\w)",
    re.IGNORECASE,
)
_NEVER = re.compile(r"(?!)")


def _compile(terms: Iterable[str]) -> re.Pattern[str]:
    """One case-insensitive whole-word pattern for ``terms`` (``*`` suffix = any word ending)."""
    parts: set[str] = set()
    for term in terms:
        words = term.lower().split()
        if words:
            parts.add(
                r"\s+".join(re.escape(w[:-1]) + r"\w*" if w.endswith("*") else re.escape(w) for w in words)
            )
    if not parts:
        return _NEVER
    ordered = sorted(parts, key=lambda p: (-len(p), p))
    return re.compile(r"(?<!\w)(?:" + "|".join(ordered) + r")(?!\w)", re.IGNORECASE)


_RUMOUR = _compile(_RUMOUR_TERMS)
_SECURITY = _compile(_SECURITY_TERMS)
_INSOLVENCY = _compile(_INSOLVENCY_TERMS)
_DEPEG = _compile(_DEPEG_TERMS)
_BAN = _compile(_BAN_TERMS)
_TRADING = _compile(_TRADING_TERMS)
_INDONESIA = _compile(_INDONESIA_TERMS)
_REGULATOR = _compile(_REGULATOR_TERMS)
_ENFORCEMENT = _compile(_ENFORCEMENT_TERMS)
_DELIST = _compile(_DELIST_TERMS)
_LISTING = _compile(_LISTING_TERMS)
_HAWKISH = _compile(_HAWKISH_TERMS)
_SANCTION = _compile(_SANCTION_TERMS)
_SANCTION_LIFT = _compile(_SANCTION_LIFT_TERMS)
_APPROVAL = _compile(_APPROVAL_TERMS)
_ETF = _compile(_ETF_TERMS)
_INFLOW = _compile(_INFLOW_TERMS)
_CLARITY = _compile(_CLARITY_TERMS)
_ADOPTION = _compile(_ADOPTION_TERMS)
_EXCHANGE_WORD = _compile(_EXCHANGE_WORDS)
_CATEGORY_PATTERNS: dict[str, re.Pattern[str]] = {c: _compile(t) for c, t in _CATEGORY_TERMS.items()}
_NEGATIVE = _compile(_NEGATIVE_WORDS)
_POSITIVE = _compile(_POSITIVE_WORDS)


@dataclass(frozen=True, slots=True)
class Assessment:
    categories: tuple[str, ...]
    assets: tuple[str, ...]
    exchanges: tuple[str, ...]
    sentiment: str
    impact: str
    relevant: bool
    confidence: str
    rule_hits: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _Lexicon:
    # symbol -> (upper-case symbol pattern, cashtag pattern, names pattern)
    assets: tuple[tuple[str, re.Pattern[str], re.Pattern[str], re.Pattern[str]], ...]
    exchanges: tuple[tuple[str, re.Pattern[str]], ...]
    crypto_terms: re.Pattern[str]


_LEXICON_CACHE: dict[int, tuple[AliasesFile, _Lexicon]] = {}


def _lexicon(aliases: AliasesFile) -> _Lexicon:
    cached = _LEXICON_CACHE.get(id(aliases))
    if cached is not None and cached[0] is aliases:
        return cached[1]
    assets = []
    for symbol, names in aliases.assets.items():
        escaped = re.escape(symbol)
        upper = re.compile(rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])")
        cashtag = re.compile(rf"(?<![\w$])\${escaped}(?![A-Za-z0-9])", re.IGNORECASE)
        # A name equal to the symbol ("sol") would match the lower-case word; symbols are upper-case only.
        assets.append(
            (symbol, upper, cashtag, _compile(n for n in names if n.strip().lower() != symbol.lower()))
        )
    exchange_names: dict[str, set[str]] = {code: {code} for code in DEFAULT_EXCHANGES}
    for code, names in aliases.exchanges.items():
        exchange_names.setdefault(code, {code}).update(names)
    exchanges = tuple((code, _compile(names)) for code, names in sorted(exchange_names.items()))
    lexicon = _Lexicon(
        assets=tuple(assets),
        exchanges=exchanges,
        crypto_terms=_compile((*_CRYPTO_TERMS, *aliases.crypto_terms)),
    )
    if len(_LEXICON_CACHE) >= 8:
        _LEXICON_CACHE.clear()
    _LEXICON_CACHE[id(aliases)] = (aliases, lexicon)
    return lexicon


def _prepare(text: str) -> str:
    return _SPACES.sub(" ", _INTRA_WORD_HYPHEN.sub(" ", text)).strip()


def _venue_word(text: str) -> bool:
    """ "Exchange" or "bursa kripto" names a trading venue (not the SEC, an ETF or an exchange rate)."""
    return bool(_EXCHANGE_WORD.search(_NOT_A_VENUE.sub(" ", text)))


def _depeg_size_pct(text: str) -> float:
    """Largest depeg size named in ``text``: a percentage, or the distance of a "$0.xx" price from $1."""
    sizes = [float(m.group(1).replace(",", ".")) for m in _PERCENT.finditer(text)]
    sizes += [(1.0 - float("0." + m.group(1))) * 100.0 for m in _SUB_DOLLAR_PRICE.finditer(text)]
    return max(sizes, default=0.0)


def _impact(
    text: str,
    *,
    assets: frozenset[str],
    exchanges: frozenset[str],
    categories: frozenset[str],
    focus: frozenset[str],
    crypto: bool,
    verification: str,
    tier: str,
    hits: list[str],
) -> str:
    """Impact rules v1 (SPEC §B.1 table), first match wins. ``hits`` collects the rules that fired."""
    verified = verification in VERIFIED
    official = verification == "official" or tier == "official"
    focus_named = bool(assets & focus)
    security = bool(_SECURITY.search(text))
    tether = "USDT" in assets or "tether" in exchanges

    if _RUMOUR.search(text):
        hits.append("uncertain:rumour")
        return "UNCERTAIN"

    very_negative: list[str] = []
    if exchanges & SEVERE_EXCHANGES and (
        security or _INSOLVENCY.search(text) or _WITHDRAWALS_HALTED.search(text)
    ):
        very_negative.append("very_negative:exchange_failure")
    if tether and _DEPEG.search(text) and _depeg_size_pct(text) > DEPEG_THRESHOLD_PCT:
        very_negative.append("very_negative:usdt_depeg")
    indonesia = _INDONESIA.search(text) or _INDONESIA_ABBREV.search(text)
    if indonesia and _BAN.search(text) and _TRADING.search(text) and crypto:
        very_negative.append("very_negative:indonesia_crypto_ban")
    if security and focus_named:
        very_negative.append("very_negative:focus_asset_exploit")
    if very_negative:
        hits.extend(very_negative)
        if verified:
            return "VERY_NEGATIVE"
        hits.append("uncertain:unverified_very_candidate")
        return "UNCERTAIN"

    regulatory = (
        bool(_REGULATOR.search(text)) or "regulation_enforcement" in categories or bool(_ETF.search(text))
    )
    if _APPROVAL.search(text) and regulatory and focus_named:
        hits.append("very_positive:focus_asset_approval")
        if official:
            return "VERY_POSITIVE"
        if not verified:
            hits.append("uncertain:unverified_very_candidate")
            return "UNCERTAIN"
        # Confirmed by two publishers but not official: falls through to POSITIVE.

    against = bool(exchanges) or _venue_word(text) or bool(assets & TOP_ASSETS)
    if _REGULATOR.search(text) and _ENFORCEMENT.search(text) and against:
        hits.append("negative:enforcement")
        return "NEGATIVE"
    if _DELIST.search(text) and focus_named:
        hits.append("negative:focus_asset_delisting")
        return "NEGATIVE"
    if _HAWKISH.search(text):
        hits.append("negative:hawkish_macro")
        return "NEGATIVE"
    if _SANCTION.search(text) and not _SANCTION_LIFT.search(text):
        hits.append("negative:sanctions")
        return "NEGATIVE"
    if security:
        hits.append("negative:exploit")
        return "NEGATIVE"

    if _ETF.search(text) and (_APPROVAL.search(text) or _INFLOW.search(text)):
        hits.append("positive:etf")
        return "POSITIVE"
    if _CLARITY.search(text):
        hits.append("positive:regulatory_clarity")
        return "POSITIVE"
    if _ADOPTION.search(text):
        hits.append("positive:adoption")
        return "POSITIVE"
    if _LISTING.search(text) and exchanges and focus_named:
        hits.append("positive:focus_asset_listing")
        return "POSITIVE"
    return "NEUTRAL"


def _sentiment(text: str, impact: str, rumour: bool) -> str:
    if rumour:
        return "uncertain"
    if impact in ("VERY_NEGATIVE", "NEGATIVE"):
        return "negative"
    if impact in ("VERY_POSITIVE", "POSITIVE"):
        return "positive"
    negative = len(_NEGATIVE.findall(text))
    positive = len(_POSITIVE.findall(text))
    if negative > positive:
        return "negative"
    if positive > negative:
        return "positive"
    return "neutral"


def assess(
    title: str,
    summary: str,
    *,
    lang: str | None,
    aliases: AliasesFile,
    focus_assets: frozenset[str],
    verification: str,
    tier: str,
) -> Assessment:
    """Classify one item. ``verification`` is the cluster's (``confirm.verification``); ``tier`` the source's.
    ``lang`` is accepted for the interface; the lexicons are bilingual, so v1 does not branch on it."""
    del lang
    if verification not in VERIFICATIONS:
        raise ValueError(f"unknown verification {verification!r}")
    if tier not in TIERS:
        raise ValueError(f"unknown tier {tier!r}")
    text = _prepare(f"{title}\n{summary}")
    lexicon = _lexicon(aliases)
    hits: list[str] = []

    assets = frozenset(
        symbol
        for symbol, upper, cashtag, names in lexicon.assets
        if upper.search(text) or cashtag.search(text) or names.search(text)
    )
    crypto = bool(assets) or bool(lexicon.crypto_terms.search(text))
    exchanges = {code for code, names in lexicon.exchanges if names.search(text)}
    crypto = crypto or bool(exchanges - AMBIGUOUS_EXCHANGES)
    if not crypto:
        exchanges -= AMBIGUOUS_EXCHANGES
    if crypto:
        hits.append("crypto")

    categories = {c for c, pattern in _CATEGORY_PATTERNS.items() if pattern.search(text)}
    if "exchange_operations" in categories and not (exchanges or _venue_word(text)):
        categories.discard("exchange_operations")
    if _WITHDRAWALS_HALTED.search(text) and (exchanges or _venue_word(text)):
        categories.add("exchange_operations")
    if assets:
        categories.add("crypto_asset_specific")
    ordered_categories = tuple(c for c in CATEGORIES if c in categories)

    relevant = crypto or bool(categories & {"rates_central_banks", "inflation_macro_data"})
    rumour = bool(_RUMOUR.search(text))
    if relevant:
        impact = _impact(
            text,
            assets=assets,
            exchanges=frozenset(exchanges),
            categories=frozenset(categories),
            focus=focus_assets,
            crypto=crypto,
            verification=verification,
            tier=tier,
            hits=hits,
        )
    else:
        hits.append("not_relevant")
        impact = "NEUTRAL"

    if rumour:
        confidence = "low"
    elif verification in VERIFIED or tier == "official":
        confidence = "high"
    elif tier in ("major", "crypto_media"):
        confidence = "medium"
    else:
        confidence = "low"

    return Assessment(
        categories=ordered_categories,
        assets=tuple(sorted(assets)),
        exchanges=tuple(sorted(exchanges)),
        sentiment=_sentiment(text, impact, rumour),
        impact=impact,
        relevant=relevant,
        confidence=confidence,
        rule_hits=tuple(hits),
    )
