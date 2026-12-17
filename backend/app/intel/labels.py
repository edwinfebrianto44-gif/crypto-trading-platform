"""Q4 labelling (SPEC §B.1): export a sample of items for the user to label, and score the rule labels.

The export is stratified by rule impact with equal allocation: each class gets up to ``n / classes`` rows and
unused room goes to the larger classes, so rare classes (VERY_*) are not crowded out by NEUTRAL. Rule labels
are not exported and rows are shuffled, so the user is not anchored by them. Accuracy is therefore measured on
the stratified sample, not weighted by how often each class occurs.
"""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from app.intel.classify import IMPACTS

EXPORT_COLUMNS: tuple[str, ...] = (
    "item_id",
    "first_seen_at_wib",
    "source",
    "title",
    "url",
    "label_impact",
    "label_relevant",
)
WIB = timezone(timedelta(hours=7), "WIB")
Q4_MIN_ACCURACY = 0.70
VERY_CLASSES: frozenset[str] = frozenset({"VERY_NEGATIVE", "VERY_POSITIVE"})


def _wib(value: datetime | str) -> str:
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    if moment.tzinfo is None:
        raise ValueError("first_seen_at must be timezone-aware")
    return moment.astimezone(WIB).strftime("%Y-%m-%d %H:%M")


def _allocate(sizes: Mapping[str, int], n: int) -> dict[str, int]:
    """Equal allocation with water-filling: small strata are taken whole, the rest share what is left."""
    quota = dict.fromkeys(sizes, 0)
    remaining = min(n, sum(sizes.values()))
    open_strata = sorted(k for k, size in sizes.items() if size > 0)
    while remaining > 0 and open_strata:
        share, extra = divmod(remaining, len(open_strata))
        for index, key in enumerate(open_strata):
            take = min(share + (1 if index < extra else 0), sizes[key] - quota[key])
            quota[key] += take
            remaining -= take
        open_strata = [k for k in open_strata if quota[k] < sizes[k]]
    return quota


def export_rows(items: Sequence[Mapping[str, Any]], *, n: int, seed: int) -> list[dict[str, str]]:
    """``items``: mappings with ``id``, ``first_seen_at`` (aware datetime or ISO text), ``source``, ``title``,
    ``url`` and the rule ``impact``. Returns at most ``n`` rows with ``EXPORT_COLUMNS`` and empty labels."""
    if n < 0:
        raise ValueError("n must not be negative")
    strata: dict[str, list[Mapping[str, Any]]] = {}
    for item in sorted(items, key=lambda i: int(i["id"])):
        strata.setdefault(str(item["impact"]), []).append(item)
    rng = random.Random(seed)  # noqa: S311 - reproducible sampling, not security
    quota = _allocate({k: len(v) for k, v in strata.items()}, n)
    chosen: list[Mapping[str, Any]] = []
    for key in sorted(strata):
        chosen.extend(rng.sample(strata[key], quota[key]))
    rng.shuffle(chosen)
    return [
        {
            "item_id": str(int(item["id"])),
            "first_seen_at_wib": _wib(item["first_seen_at"]),
            "source": str(item["source"]),
            "title": str(item["title"]),
            "url": str(item["url"]),
            "label_impact": "",
            "label_relevant": "",
        }
        for item in chosen
    ]


def _normalise_impact(text: str) -> str:
    return "_".join(text.strip().upper().replace("-", " ").split())


def _ratio(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def score(labels: Sequence[Mapping[str, str]], rule_impacts: Mapping[int, str]) -> dict[str, Any]:
    """Compare the user's ``label_impact`` (truth) with the rule impact per ``item_id``.

    Rows without a label, with an unknown id or with an invalid class are skipped and counted. The confusion
    matrix is ``confusion[label][rule]`` over all six classes.
    """
    skipped = {"unlabelled": 0, "unknown_id": 0, "invalid": 0}
    pairs: list[tuple[int, str, str]] = []
    for row in labels:
        raw_label = (row.get("label_impact") or "").strip()
        if not raw_label:
            skipped["unlabelled"] += 1
            continue
        label = _normalise_impact(raw_label)
        try:
            item_id = int((row.get("item_id") or "").strip())
        except ValueError:
            skipped["invalid"] += 1
            continue
        rule = rule_impacts.get(item_id)
        if rule is None:
            skipped["unknown_id"] += 1
            continue
        if label not in IMPACTS or rule not in IMPACTS:
            skipped["invalid"] += 1
            continue
        pairs.append((item_id, label, rule))

    confusion = {label: dict.fromkeys(IMPACTS, 0) for label in IMPACTS}
    for _, label, rule in pairs:
        confusion[label][rule] += 1
    correct = sum(1 for _, label, rule in pairs if label == rule)
    per_class: dict[str, dict[str, Any]] = {}
    for cls in IMPACTS:
        true_positive = confusion[cls][cls]
        predicted = sum(confusion[label][cls] for label in IMPACTS)
        support = sum(confusion[cls].values())
        per_class[cls] = {
            "precision": _ratio(true_positive, predicted),
            "recall": _ratio(true_positive, support),
            "predicted": predicted,
            "support": support,
        }
    accuracy = _ratio(correct, len(pairs))
    return {
        "n": len(pairs),
        "accuracy": accuracy,
        "q4_min_accuracy": Q4_MIN_ACCURACY,
        "q4_passed": accuracy is not None and accuracy >= Q4_MIN_ACCURACY,
        "per_class": per_class,
        "confusion": confusion,
        "very_misclassified": [
            {"item_id": item_id, "label": label, "rule": rule}
            for item_id, label, rule in sorted(pairs)
            if label != rule and (label in VERY_CLASSES or rule in VERY_CLASSES)
        ],
        "skipped": skipped,
    }
