"""Normalisation of feed items (SPEC §B.1 pipeline step 2): canonical URLs, publication times, titles.

Pure functions. Publication times are never guessed: a time without a zone or an unreadable value gives None
and the runner falls back to ``first_seen_at``.
"""

from __future__ import annotations

import hashlib
import html
import re
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import unquote_plus, urlsplit, urlunsplit

MAX_TITLE_CHARS = 300  # news_items.title CHECK
MAX_SUMMARY_CHARS = 1000  # news_items.summary CHECK

# Query parameters that only track the reader; ``utm_*`` is matched as a prefix.
TRACKING_PARAMS = frozenset({"ref", "fbclid", "gclid", "mc_cid", "mc_eid"})
_TRACKING_PREFIX = "utm_"

# A tag starts with a letter, "/", "!" or "?" after "<", so "BTC < $100k" keeps its text.
_TAG_RE = re.compile(r"<[A-Za-z/!?][^<>]*>")
# Letters and digits; everything else (punctuation, symbols, "_") separates tokens.
_WORD_RE = re.compile(r"[^\W_]+")
MIN_TOKEN_CHARS = 2


# Function words only. Negations ("not", "no", "tidak", "belum") and direction words ("up", "down", "out",
# "off", "naik", "turun") stay: "Bitcoin up 5%" and "Bitcoin down 5%" are different stories.
def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


STOPWORDS_EN = _words(
    """
    a an the and or but nor of to in on at for with by from as into onto about after before over under than
    then so if is are was were be been being am it its this that these those has have had having do does did
    will would can could should shall may might must he she they them his her hers their theirs we us our you
    your yours me my who whom whose which what when where why how all any some such via amid vs per also just
    says said say here there again more most very
    """
)
STOPWORDS_ID = _words(
    """
    yang dan di ke dari untuk dengan pada ini itu dalam akan adalah ialah atau juga oleh sebagai bagi karena
    saat ketika setelah sebelum hingga sampai para telah sudah masih bisa dapat lebih agar supaya namun tetapi
    tapi serta tersebut kepada ada jadi kata ia dia mereka kami kita anda saya pun lah kah bahwa sejak antara
    terhadap secara seperti yakni yaitu maupun bagaimana mengapa apa siapa kapan dimana sang si nya
    """
)
STOPWORDS = STOPWORDS_EN | STOPWORDS_ID


def canonical_url(url: str) -> str:
    """https scheme, lower-case host without user info or default port, tracking parameters, fragment and
    trailing "/" removed. The remaining query keeps its order and encoding. Raises ``ValueError`` for a URL
    that is not http(s) or has no host."""
    parts = urlsplit(url.strip())
    if parts.scheme.lower() not in {"http", "https", ""}:
        raise ValueError(f"not an http(s) URL: {url!r}")
    host = (parts.hostname or "").rstrip(".")
    if not host:
        raise ValueError(f"URL without host: {url!r}")
    netloc = f"[{host}]" if ":" in host else host  # IPv6 literal
    if parts.port is not None and parts.port not in (80, 443):
        netloc = f"{netloc}:{parts.port}"
    kept = [pair for pair in parts.query.split("&") if pair and not _is_tracking(pair)]
    return urlunsplit(("https", netloc, parts.path.rstrip("/"), "&".join(kept), ""))


def _is_tracking(pair: str) -> bool:
    key = unquote_plus(pair.split("=", 1)[0]).strip().lower()
    return key in TRACKING_PARAMS or key.startswith(_TRACKING_PREFIX)


def parse_published(raw: str | None) -> datetime | None:
    """RFC 3339 / ISO 8601 (``datetime.fromisoformat``) or RFC 822 (``email.utils``), as UTC. A value without
    a time zone (including RFC 822 "-0000", "unknown zone") or an unreadable value gives None."""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    parsed: datetime | None
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError, OverflowError):
            return None
    if parsed is None or parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    try:
        return parsed.astimezone(UTC)
    except (OverflowError, ValueError):
        return None


def clean_text(text: str, *, limit: int) -> str:
    """HTML-unescape, strip tags, collapse white space, cut to ``limit`` characters."""
    stripped = _TAG_RE.sub(" ", html.unescape(text or ""))
    return " ".join(stripped.split())[:limit].rstrip()


def clean_title(text: str) -> str:
    return clean_text(text, limit=MAX_TITLE_CHARS)


def title_tokens(title: str) -> frozenset[str]:
    """Lower-case words of at least two characters, punctuation removed, English and Indonesian stop words
    removed. "Binance's" gives "binance" (the lone "s" is too short)."""
    return frozenset(
        word
        for word in _WORD_RE.findall(title.lower())
        if len(word) >= MIN_TOKEN_CHARS and word not in STOPWORDS
    )


def title_key(title: str) -> str:
    """Stable hash (SHA-256, 32 hex characters) of the normalised title: its sorted token set, or the
    lower-cased title when it has no tokens. Equal keys imply a Jaccard similarity of 1."""
    tokens = title_tokens(title)
    normalised = " ".join(sorted(tokens)) if tokens else " ".join(title.lower().split())
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()[:32]
