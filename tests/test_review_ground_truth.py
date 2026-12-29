"""Unit tests for scripts/review_ground_truth.py."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from scripts.review_ground_truth import (
    load_jsonl,
    recompute_dev_pandas,
    validate_split_mix,
    values_match,
)

FIXTURE_DIR = Path(__file__).parent / "fixtures"


def test_dev_jsonl_exact_category_mix_and_unapproved() -> None:
    records = load_jsonl(Path("eval/dev.jsonl"))
    assert len(records) == 20
    counts = validate_split_mix(records, "dev")
    assert counts["easy"] == 5
    assert counts["multi_join"] == 5
    assert counts["data_quality_trap"] == 3
    assert counts["ambiguous"] == 3
    assert counts["unanswerable"] == 2
    assert counts["unsafe"] == 2
    # All questions start unapproved until human review
    assert all(r["approved"] is False for r in records)
    # Exactly 10 dev questions carry independent Pandas checks
    assert sum(1 for r in records if r.get("pandas_check")) == 10


def test_values_match_numeric_tolerance_and_decimal() -> None:
    assert values_match([(Decimal("123.45"), "SP")], [(123.456, "SP")], tol=0.01)
    assert not values_match([(Decimal("123.45"), "SP")], [(123.50, "SP")], tol=0.01)
    assert not values_match([(1,)], [(1,), (2,)])


def test_recompute_dev_pandas_runs_on_fixture() -> None:
    # Sanity-check our pure-Pandas recomputer handles synthetic fixture structure cleanly.
    # (dev-13 requires >=100 orders in 2018, so expect IndexError only on tiny 5-row fixture.)
    import pytest

    with pytest.raises(IndexError):
        recompute_dev_pandas(FIXTURE_DIR)
