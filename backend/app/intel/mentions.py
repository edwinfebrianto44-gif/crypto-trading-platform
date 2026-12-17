"""Bluesky mention counts per asset and 15-minute bucket (S6), the input of the M10 baselines.

``AssetMatcher`` finds the tracked assets a post names: cashtags (``$BTC``, any case), symbols as upper-case
whole words (``BTC``; ``btc`` or ``sol`` in lower case are not symbols) and names or aliases as
case-insensitive whole words (``bitcoin``, ``bitcoin cash``; the longest name wins at a position, also when
it belongs to an untracked asset of the alias file). Text is NFKC-normalised first, so styled and fullwidth
letters count as plain ones. Aliases are used as given: ambiguous words (``sol``) belong out of the alias
file.

``BucketCounter`` counts mentions per tracked asset in buckets of ``bucket_s`` seconds of Jetstream event
time. Spam filters (SPEC §B.9) move a mention from ``mentions`` to ``spam_filtered``: link-only posts, the
same text (whitespace collapsed) within one hour, and an author's mentions of one asset beyond
``author_hour_cap`` within one hour (every mention counts toward the cap, filtered or not). A post URI counts
once per bucket (Jetstream replays from the cursor inclusively, at least once); posts of a bucket that was
already flushed are dropped (``late``), so each bucket is reported exactly once. Deletes are not subtracted.
"""

from __future__ import annotations

import bisect
import hashlib
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import MappingProxyType

from app.intel.jetstream import Post
from app.schemas.feeds import AliasesFile

HOUR_US = 3_600_000_000
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SYMBOL_RE = re.compile(r"[A-Z0-9]{2,15}")


def _name_key(name: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", name).lower().split())


def _symbols(assets: Iterable[str], *, required: bool = True) -> frozenset[str]:
    symbols = frozenset(asset.strip().upper() for asset in assets)
    invalid = sorted(symbol for symbol in symbols if not _SYMBOL_RE.fullmatch(symbol))
    if invalid:
        raise ValueError(f"asset symbols must be 2-15 upper-case letters or digits: {', '.join(invalid)}")
    if required and not symbols:
        raise ValueError("at least one asset is required")
    return symbols


@dataclass(frozen=True, slots=True)
class AssetMatcher:
    """``symbols``: tracked assets; ``names``: name or alias (any case) -> asset symbol. Names may point to
    untracked assets: they take part in longest-name matching (``bitcoin cash`` is not ``bitcoin``) but are
    never reported."""

    symbols: frozenset[str]
    names: Mapping[str, str]
    _cashtag: re.Pattern[str] = field(init=False, repr=False, compare=False)
    _symbol: re.Pattern[str] = field(init=False, repr=False, compare=False)
    _name: re.Pattern[str] | None = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        symbols = _symbols(self.symbols)
        names: dict[str, str] = {}
        _symbols(self.names.values(), required=False)  # every target must be a valid symbol
        for name, target in self.names.items():
            key, asset = _name_key(name), target.strip().upper()
            if not key:
                raise ValueError(f"empty name for {asset}")
            if names.setdefault(key, asset) != asset:
                raise ValueError(f"name {name!r} points to both {names[key]} and {asset}")
        tickers = "|".join(re.escape(symbol) for symbol in sorted(symbols, key=lambda s: (-len(s), s)))
        cashtag = re.compile(rf"(?<![\w$])\$({tickers})(?!\w)", re.IGNORECASE)
        name_pattern = None
        if names:
            ordered = sorted(names, key=lambda key: (-len(key), key))
            phrases = "|".join(r"\s+".join(re.escape(word) for word in key.split()) for key in ordered)
            name_pattern = re.compile(rf"(?<!\w)(?:{phrases})(?!\w)", re.IGNORECASE)
        object.__setattr__(self, "symbols", symbols)
        object.__setattr__(self, "names", MappingProxyType(names))
        object.__setattr__(self, "_cashtag", cashtag)
        object.__setattr__(self, "_symbol", re.compile(rf"(?<![\w$])(?:{tickers})(?!\w)"))
        object.__setattr__(self, "_name", name_pattern)

    @classmethod
    def from_aliases(cls, aliases: AliasesFile, assets: Iterable[str]) -> AssetMatcher:
        """Matcher for the tracked ``assets`` with the names of every asset in ``aliases.assets`` (untracked
        ones only to let their longer names win). A tracked asset without aliases is matched by symbol and
        cashtag only.

        Raises ValueError when one name (after NFKC, case and space folding) belongs to two assets.
        """
        symbols = _symbols(assets)
        names: dict[str, str] = {}
        for symbol, listed in sorted(aliases.assets.items()):
            for name in listed:
                key = _name_key(name)
                if names.setdefault(key, symbol) != symbol:
                    raise ValueError(f"alias {name!r} belongs to both {names[key]} and {symbol}")
        return cls(symbols=symbols, names=names)

    def assets_in(self, text: str) -> frozenset[str]:
        """The tracked assets named in ``text`` (cashtag, upper-case symbol, name or alias)."""
        if not text:
            return frozenset()
        normalized = unicodedata.normalize("NFKC", text)
        found = {match.group(1).upper() for match in self._cashtag.finditer(normalized)}
        found.update(match.group(0) for match in self._symbol.finditer(normalized))
        if self._name is not None:
            for match in self._name.finditer(normalized):
                asset = self.names.get(_name_key(match.group(0)))
                if asset is not None:
                    found.add(asset)
        return frozenset(found & self.symbols)


@dataclass(frozen=True, slots=True)
class BucketCount:
    """One ``community_metrics`` row. ``posts``: created posts seen in the bucket, the same on every asset row
    of the bucket; far below the usual level means the bucket was only partly observed."""

    bucket: datetime
    asset: str
    mentions: int
    unique_authors: int
    spam_filtered: int
    posts: int = 0


@dataclass(slots=True)
class _Bucket:
    seen: set[int] = field(default_factory=set)  # hash(uri); about 30,000 posts per 15 minutes
    posts: int = 0
    mentions: Counter[str] = field(default_factory=Counter)
    spam: Counter[str] = field(default_factory=Counter)
    authors: defaultdict[str, set[str]] = field(default_factory=lambda: defaultdict(set))


class BucketCounter:
    """Mention counter for the tracked ``assets``. Call ``add`` for every created post, also without assets:
    a bucket in which no post was seen yields no rows (a gap is no data, not zero)."""

    def __init__(self, *, assets: Iterable[str], bucket_s: int = 900, author_hour_cap: int = 10) -> None:
        if isinstance(bucket_s, bool) or not isinstance(bucket_s, int) or not 60 <= bucket_s <= 3600:
            raise ValueError(f"bucket_s must be an integer from 60 to 3600, not {bucket_s!r}")
        if 3600 % bucket_s:
            raise ValueError(f"bucket_s must divide an hour (same-hour baselines), not {bucket_s}")
        if author_hour_cap < 1:
            raise ValueError(f"author_hour_cap must be at least 1, not {author_hour_cap}")
        self.assets = _symbols(assets)
        self.bucket_s = bucket_s
        self.author_hour_cap = author_hour_cap
        self.replayed = 0  # posts seen again in an open bucket (cursor replay)
        self.late = 0  # posts of a bucket that was already flushed
        self._bucket_us = bucket_s * 1_000_000
        self._open: dict[int, _Bucket] = {}
        self._closed_before_us: int | None = None
        self._texts: dict[bytes, int] = {}  # text digest -> newest time_us
        self._authors: dict[tuple[str, str], list[int]] = {}  # (did, asset) -> sorted time_us

    def add(self, post: Post, assets: frozenset[str]) -> None:
        """Count ``post`` for the tracked assets among ``assets``; replays and late posts change nothing."""
        start = post.time_us - post.time_us % self._bucket_us
        if self._closed_before_us is not None and start < self._closed_before_us:
            self.late += 1
            return
        bucket = self._open.get(start)
        if bucket is None:
            bucket = self._open[start] = _Bucket()
        key = hash(post.uri)
        if key in bucket.seen:
            self.replayed += 1
            return
        bucket.seen.add(key)
        bucket.posts += 1
        tracked = assets & self.assets
        if not tracked:
            return
        repeated = self._repeated_text(post)
        for asset in tracked:
            over_cap = self._over_cap(post.did, asset, post.time_us)
            if post.link_only or repeated or over_cap:
                bucket.spam[asset] += 1
            else:
                bucket.mentions[asset] += 1
                bucket.authors[asset].add(post.did)

    def flush(self, before_us: int) -> list[BucketCount]:
        """Rows of every open bucket that ends at or before ``before_us``: one per tracked asset and bucket,
        zeros included, ordered by bucket and asset. Those buckets close; their posts count as ``late`` then.

        Pass Jetstream event time (the newest ``time_us``, minus a grace if wanted), not the wall clock: while
        the connection is down no event arrives, so the replay after a reconnect still finds its bucket open.
        """
        if isinstance(before_us, bool) or not isinstance(before_us, int) or before_us < 0:
            raise ValueError(f"before_us must be a unix time in microseconds, not {before_us!r}")
        cutoff = before_us - before_us % self._bucket_us
        if self._closed_before_us is not None and cutoff <= self._closed_before_us:
            return []
        rows: list[BucketCount] = []
        for start in sorted(start for start in self._open if start < cutoff):
            bucket = self._open.pop(start)
            moment = _EPOCH + timedelta(microseconds=start)
            rows.extend(
                BucketCount(
                    bucket=moment,
                    asset=asset,
                    mentions=bucket.mentions[asset],
                    unique_authors=len(bucket.authors.get(asset, ())),
                    spam_filtered=bucket.spam[asset],
                    posts=bucket.posts,
                )
                for asset in sorted(self.assets)
            )
        self._closed_before_us = cutoff
        self._prune(cutoff - HOUR_US)
        return rows

    def _repeated_text(self, post: Post) -> bool:
        key = hashlib.blake2b(" ".join(post.text.split()).encode("utf-8"), digest_size=16).digest()
        last = self._texts.get(key)
        self._texts[key] = post.time_us if last is None else max(last, post.time_us)
        return last is not None and abs(post.time_us - last) < HOUR_US

    def _over_cap(self, did: str, asset: str, time_us: int) -> bool:
        times = self._authors.setdefault((did, asset), [])
        recent = bisect.bisect_right(times, time_us) - bisect.bisect_right(times, time_us - HOUR_US)
        bisect.insort(times, time_us)
        return recent >= self.author_hour_cap

    def _prune(self, horizon_us: int) -> None:
        """Forget texts and author mentions older than ``horizon_us``: posts before the closed buckets are no
        longer accepted, so these can no longer fall within an hour of an accepted post."""
        self._texts = {key: last for key, last in self._texts.items() if last >= horizon_us}
        for author in list(self._authors):
            times = self._authors[author]
            del times[: bisect.bisect_left(times, horizon_us)]
            if not times:
                del self._authors[author]
