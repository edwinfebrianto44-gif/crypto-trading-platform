"""Q4 labelling export and score (SPEC §B.1)."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest

from app.intel.labels import EXPORT_COLUMNS, export_rows, score

SEED = 20261219
BASE = datetime(2026, 12, 19, 17, 30, tzinfo=UTC)


def _items() -> list[dict[str, object]]:
    counts = {
        "NEUTRAL": 300,
        "NEGATIVE": 40,
        "POSITIVE": 30,
        "UNCERTAIN": 20,
        "VERY_NEGATIVE": 3,
        "VERY_POSITIVE": 1,
    }
    items: list[dict[str, object]] = []
    for impact, count in counts.items():
        for _ in range(count):
            item_id = len(items) + 1
            items.append(
                {
                    "id": item_id,
                    "first_seen_at": BASE + timedelta(minutes=item_id),
                    "source": "coindesk",
                    "title": f"Headline {item_id}",
                    "url": f"https://example.com/{item_id}",
                    "impact": impact,
                }
            )
    return items


def test_export_columns_and_empty_labels() -> None:
    rows = export_rows(_items(), n=100, seed=SEED)
    assert len(rows) == 100
    assert all(tuple(row) == EXPORT_COLUMNS for row in rows)
    assert all(row["label_impact"] == "" and row["label_relevant"] == "" for row in rows)
    assert len({row["item_id"] for row in rows}) == 100


def test_wib_time() -> None:
    rows = export_rows(_items()[:1], n=1, seed=SEED)
    assert rows[0]["first_seen_at_wib"] == "2026-12-20 00:31"


def test_stratified_with_equal_allocation() -> None:
    items = _items()
    impact_of = {str(item["id"]): item["impact"] for item in items}
    rows = export_rows(items, n=100, seed=SEED)
    counts = Counter(impact_of[row["item_id"]] for row in rows)
    # Small classes are taken whole; the rest share the remaining room equally.
    assert counts["VERY_NEGATIVE"] == 3
    assert counts["VERY_POSITIVE"] == 1
    assert counts["UNCERTAIN"] == 20
    assert (counts["NEGATIVE"], counts["NEUTRAL"], counts["POSITIVE"]) == (26, 25, 25)


def test_export_is_reproducible_and_order_independent() -> None:
    items = _items()
    first = export_rows(items, n=60, seed=SEED)
    assert export_rows(list(reversed(items)), n=60, seed=SEED) == first
    assert export_rows(items, n=60, seed=SEED + 1) != first


def test_rows_are_shuffled_not_grouped_by_rule_class() -> None:
    items = _items()
    impact_of = {str(item["id"]): item["impact"] for item in items}
    sequence = [impact_of[row["item_id"]] for row in export_rows(items, n=100, seed=SEED)]
    assert sequence != sorted(sequence)
    assert "impact" not in EXPORT_COLUMNS


def test_export_small_population_and_bad_n() -> None:
    assert len(export_rows(_items()[:5], n=100, seed=SEED)) == 5
    assert export_rows([], n=10, seed=SEED) == []
    with pytest.raises(ValueError, match="negative"):
        export_rows(_items(), n=-1, seed=SEED)


def test_naive_time_is_rejected() -> None:
    item = dict(_items()[0], first_seen_at=datetime(2026, 12, 19, 12, 0))
    with pytest.raises(ValueError, match="timezone"):
        export_rows([item], n=1, seed=SEED)


def test_score() -> None:
    rule = {1: "NEUTRAL", 2: "NEUTRAL", 3: "NEGATIVE", 4: "VERY_NEGATIVE", 5: "POSITIVE", 6: "UNCERTAIN"}
    labels = [
        {"item_id": "1", "label_impact": "neutral", "label_relevant": "0"},
        {"item_id": "2", "label_impact": "NEGATIVE", "label_relevant": "1"},
        {"item_id": "3", "label_impact": "negative", "label_relevant": "1"},
        {"item_id": "4", "label_impact": "very negative", "label_relevant": "1"},
        {"item_id": "5", "label_impact": "VERY_POSITIVE", "label_relevant": "1"},
        {"item_id": "6", "label_impact": "", "label_relevant": ""},
        {"item_id": "99", "label_impact": "NEUTRAL", "label_relevant": "0"},
        {"item_id": "x", "label_impact": "NEUTRAL", "label_relevant": "0"},
        {"item_id": "1", "label_impact": "MAYBE", "label_relevant": "0"},
    ]
    result = score(labels, rule)
    assert result["n"] == 5
    assert result["accuracy"] == pytest.approx(3 / 5)
    assert result["q4_passed"] is False
    assert result["skipped"] == {"unlabelled": 1, "unknown_id": 1, "invalid": 2}
    assert result["confusion"]["NEGATIVE"]["NEUTRAL"] == 1
    assert result["confusion"]["VERY_POSITIVE"]["POSITIVE"] == 1
    neutral = result["per_class"]["NEUTRAL"]
    assert (neutral["precision"], neutral["recall"]) == (pytest.approx(0.5), pytest.approx(1.0))
    negative = result["per_class"]["NEGATIVE"]
    assert (negative["precision"], negative["recall"]) == (pytest.approx(1.0), pytest.approx(0.5))
    assert result["per_class"]["UNCERTAIN"] == {
        "precision": None,
        "recall": None,
        "predicted": 0,
        "support": 0,
    }
    assert result["very_misclassified"] == [{"item_id": 5, "label": "VERY_POSITIVE", "rule": "POSITIVE"}]


def test_score_passes_at_70_percent_and_handles_no_labels() -> None:
    rule = {i: "NEUTRAL" for i in range(10)}
    labels = [{"item_id": str(i), "label_impact": "NEUTRAL" if i < 7 else "NEGATIVE"} for i in range(10)]
    assert score(labels, rule)["q4_passed"] is True
    empty = score([], rule)
    assert (empty["n"], empty["accuracy"], empty["q4_passed"]) == (0, None, False)
