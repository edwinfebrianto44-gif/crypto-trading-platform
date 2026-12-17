"""News routing (SPEC §B.8, ``ROUTING_VERSION = 1``): P0 ``news_critical``, P2 ``news_important``, else P3.

P0 needs a verified item (official or confirmed); an unverified item is at most P2 with the "BELUM
TERKONFIRMASI" label. ``group_key = news:<cluster_id>`` with ``level_rank`` P2 = 1 and P0 = 3, so a
confirmation escalates once. The caller decides relevance and whether the item touches the user
(``touches_user``).
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from app.intel.classify import IMPACTS, VERIFICATIONS
from app.notifier.messages import NotificationKind, Priority

ROUTING_VERSION = 1
CONFIRMED_LABEL = "TERKONFIRMASI"
UNCONFIRMED_LABEL = "BELUM TERKONFIRMASI, jangan bertindak hanya berdasarkan ini"
LEVEL_RANK: dict[Priority, int] = {Priority.P0: 3, Priority.P2: 1, Priority.P3: 0}
VERIFIED: frozenset[str] = frozenset({"official", "confirmed"})
VERY_IMPACTS: frozenset[str] = frozenset({"VERY_NEGATIVE", "VERY_POSITIVE"})
# Unverified classes that reach P2. UNCERTAIN covers both "VERY_* candidate without confirmation" and rumour
# words: the classifier's impact alone cannot tell them apart.
UNVERIFIED_P2_IMPACTS: frozenset[str] = frozenset({*VERY_IMPACTS, "NEGATIVE", "UNCERTAIN"})


@dataclass(frozen=True, slots=True)
class NewsRoute:
    priority: Priority
    kind: NotificationKind | None
    label: str | None
    level_rank: int


def group_key(cluster_id: int) -> str:
    return f"news:{cluster_id}"


def touches_user(
    assets: Collection[str],
    exchanges: Collection[str],
    *,
    open_assets: Collection[str],
    user_exchanges: Collection[str],
) -> bool:
    """Assets ∩ open positions of ``utama``, or exchanges ∩ ``INTEL_USER_EXCHANGES``, or USDT/tether named."""
    if set(assets) & set(open_assets) or set(exchanges) & {e.lower() for e in user_exchanges}:
        return True
    return "USDT" in assets or "tether" in exchanges


def route_news(*, impact: str, verification: str, relevant: bool, touches_user: bool) -> NewsRoute:
    if impact not in IMPACTS:
        raise ValueError(f"unknown impact {impact!r}")
    if verification not in VERIFICATIONS:
        raise ValueError(f"unknown verification {verification!r}")
    if relevant and touches_user:
        if verification in VERIFIED and impact in VERY_IMPACTS:
            return NewsRoute(
                Priority.P0, NotificationKind.NEWS_CRITICAL, CONFIRMED_LABEL, LEVEL_RANK[Priority.P0]
            )
        if verification == "unverified" and impact in UNVERIFIED_P2_IMPACTS:
            return NewsRoute(
                Priority.P2, NotificationKind.NEWS_IMPORTANT, UNCONFIRMED_LABEL, LEVEL_RANK[Priority.P2]
            )
    # Everything else: P3, counted in report C, never sent on its own. Irrelevant items also get P3 here;
    # the caller stores a priority for relevant items only.
    return NewsRoute(Priority.P3, None, None, LEVEL_RANK[Priority.P3])
