"""Tests for scripts/load_data.py (validation offline; DB load test when Postgres is up)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from scripts.load_data import TABLE_SPECS, count_csv_rows, load_all, validate_data_dir

FIXTURE_DIR = Path(__file__).parent / "fixtures"


def test_validate_fixture_dir_succeeds() -> None:
    resolved = validate_data_dir(FIXTURE_DIR)
    assert len(resolved) == 9
    tables = {spec.table for spec, _ in resolved}
    assert tables == {spec.table for spec in TABLE_SPECS}


def test_missing_directory_fails_clearly(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist"
    with pytest.raises(FileNotFoundError, match="olistbr/brazilian-ecommerce"):
        validate_data_dir(missing)


def test_missing_csv_file_lists_filename(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="olist_orders_dataset.csv"):
        validate_data_dir(tmp_path)


def test_header_mismatch_raises_value_error(tmp_path: Path) -> None:
    for spec in TABLE_SPECS:
        src = FIXTURE_DIR / spec.filename
        dst = tmp_path / spec.filename
        content = src.read_text(encoding="utf-8")
        if spec.table == "olist_products":
            # Simulate someone silently "fixing" the typo header
            content = content.replace("product_name_lenght", "product_name_length")
        dst.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match="Header mismatch in olist_products_dataset.csv"):
        validate_data_dir(tmp_path)


def test_count_csv_rows_handles_multiline_quoted_field() -> None:
    # r1 in fixtures has a newline inside review_comment_message; logical rows = 4
    reviews_path = FIXTURE_DIR / "olist_order_reviews_dataset.csv"
    assert count_csv_rows(reviews_path) == 4


def test_load_all_idempotent_against_postgres() -> None:
    db_url = os.environ.get("TEST_DATABASE_URL_ADMIN")
    if not db_url:
        pytest.skip("TEST_DATABASE_URL_ADMIN not set (start PostgreSQL to run DB load test)")

    first = load_all(db_url, FIXTURE_DIR)
    second = load_all(db_url, FIXTURE_DIR)
    assert first == second
    for table, (csv_n, db_n) in second.items():
        assert db_n == csv_n, f"{table}: expected {csv_n}, got {db_n}"
