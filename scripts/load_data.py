"""Idempotent loader for the Brazilian E-Commerce Public Dataset by Olist.

Loads all 9 raw CSV files into PostgreSQL schema ``raw`` while intentionally
preserving original column names (including misspellings), duplicates, nulls,
and Portuguese category strings. Never silently cleans data.

Dataset: olistbr/brazilian-ecommerce (CC BY-NC-SA 4.0, non-commercial use only).
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


@dataclass(frozen=True)
class TableSpec:
    table: str
    filename: str
    columns: tuple[str, ...]
    ddl: str
    indexes: tuple[str, ...] = ()


TABLE_SPECS: tuple[TableSpec, ...] = (
    TableSpec(
        table="olist_customers",
        filename="olist_customers_dataset.csv",
        columns=(
            "customer_id",
            "customer_unique_id",
            "customer_zip_code_prefix",
            "customer_city",
            "customer_state",
        ),
        ddl="""
        CREATE TABLE IF NOT EXISTS raw.olist_customers (
            customer_id TEXT,
            customer_unique_id TEXT,
            customer_zip_code_prefix TEXT,
            customer_city TEXT,
            customer_state TEXT
        );
        """,
        indexes=(
            "CREATE INDEX IF NOT EXISTS idx_raw_customers_id ON raw.olist_customers (customer_id);",
            "CREATE INDEX IF NOT EXISTS idx_raw_customers_unique_id ON raw.olist_customers (customer_unique_id);",
        ),
    ),
    TableSpec(
        table="olist_geolocation",
        filename="olist_geolocation_dataset.csv",
        columns=(
            "geolocation_zip_code_prefix",
            "geolocation_lat",
            "geolocation_lng",
            "geolocation_city",
            "geolocation_state",
        ),
        ddl="""
        CREATE TABLE IF NOT EXISTS raw.olist_geolocation (
            geolocation_zip_code_prefix TEXT,
            geolocation_lat DOUBLE PRECISION,
            geolocation_lng DOUBLE PRECISION,
            geolocation_city TEXT,
            geolocation_state TEXT
        );
        """,
        indexes=(
            "CREATE INDEX IF NOT EXISTS idx_raw_geo_zip ON raw.olist_geolocation (geolocation_zip_code_prefix);",
        ),
    ),
    TableSpec(
        table="olist_orders",
        filename="olist_orders_dataset.csv",
        columns=(
            "order_id",
            "customer_id",
            "order_status",
            "order_purchase_timestamp",
            "order_approved_at",
            "order_delivered_carrier_date",
            "order_delivered_customer_date",
            "order_estimated_delivery_date",
        ),
        ddl="""
        CREATE TABLE IF NOT EXISTS raw.olist_orders (
            order_id TEXT,
            customer_id TEXT,
            order_status TEXT,
            order_purchase_timestamp TIMESTAMP,
            order_approved_at TIMESTAMP,
            order_delivered_carrier_date TIMESTAMP,
            order_delivered_customer_date TIMESTAMP,
            order_estimated_delivery_date TIMESTAMP
        );
        """,
        indexes=(
            "CREATE INDEX IF NOT EXISTS idx_raw_orders_id ON raw.olist_orders (order_id);",
            "CREATE INDEX IF NOT EXISTS idx_raw_orders_customer_id ON raw.olist_orders (customer_id);",
            "CREATE INDEX IF NOT EXISTS idx_raw_orders_purchase_ts ON raw.olist_orders (order_purchase_timestamp);",
            "CREATE INDEX IF NOT EXISTS idx_raw_orders_status ON raw.olist_orders (order_status);",
        ),
    ),
    TableSpec(
        table="olist_order_items",
        filename="olist_order_items_dataset.csv",
        columns=(
            "order_id",
            "order_item_id",
            "product_id",
            "seller_id",
            "shipping_limit_date",
            "price",
            "freight_value",
        ),
        ddl="""
        CREATE TABLE IF NOT EXISTS raw.olist_order_items (
            order_id TEXT,
            order_item_id INTEGER,
            product_id TEXT,
            seller_id TEXT,
            shipping_limit_date TIMESTAMP,
            price NUMERIC(12, 2),
            freight_value NUMERIC(12, 2)
        );
        """,
        indexes=(
            "CREATE INDEX IF NOT EXISTS idx_raw_items_order_id ON raw.olist_order_items (order_id);",
            "CREATE INDEX IF NOT EXISTS idx_raw_items_product_id ON raw.olist_order_items (product_id);",
            "CREATE INDEX IF NOT EXISTS idx_raw_items_seller_id ON raw.olist_order_items (seller_id);",
        ),
    ),
    TableSpec(
        table="olist_order_payments",
        filename="olist_order_payments_dataset.csv",
        columns=(
            "order_id",
            "payment_sequential",
            "payment_type",
            "payment_installments",
            "payment_value",
        ),
        ddl="""
        CREATE TABLE IF NOT EXISTS raw.olist_order_payments (
            order_id TEXT,
            payment_sequential INTEGER,
            payment_type TEXT,
            payment_installments INTEGER,
            payment_value NUMERIC(12, 2)
        );
        """,
        indexes=(
            "CREATE INDEX IF NOT EXISTS idx_raw_payments_order_id ON raw.olist_order_payments (order_id);",
        ),
    ),
    TableSpec(
        table="olist_order_reviews",
        filename="olist_order_reviews_dataset.csv",
        columns=(
            "review_id",
            "order_id",
            "review_score",
            "review_comment_title",
            "review_comment_message",
            "review_creation_date",
            "review_answer_timestamp",
        ),
        ddl="""
        CREATE TABLE IF NOT EXISTS raw.olist_order_reviews (
            review_id TEXT,
            order_id TEXT,
            review_score INTEGER,
            review_comment_title TEXT,
            review_comment_message TEXT,
            review_creation_date TIMESTAMP,
            review_answer_timestamp TIMESTAMP
        );
        """,
        indexes=(
            "CREATE INDEX IF NOT EXISTS idx_raw_reviews_order_id ON raw.olist_order_reviews (order_id);",
        ),
    ),
    TableSpec(
        table="olist_products",
        filename="olist_products_dataset.csv",
        columns=(
            "product_id",
            "product_category_name",
            "product_name_lenght",  # Original Olist typo preserved intentionally
            "product_description_lenght",  # Original Olist typo preserved intentionally
            "product_photos_qty",
            "product_weight_g",
            "product_length_cm",
            "product_height_cm",
            "product_width_cm",
        ),
        ddl="""
        CREATE TABLE IF NOT EXISTS raw.olist_products (
            product_id TEXT,
            product_category_name TEXT,
            product_name_lenght INTEGER,
            product_description_lenght INTEGER,
            product_photos_qty INTEGER,
            product_weight_g NUMERIC(12, 2),
            product_length_cm NUMERIC(12, 2),
            product_height_cm NUMERIC(12, 2),
            product_width_cm NUMERIC(12, 2)
        );
        """,
        indexes=(
            "CREATE INDEX IF NOT EXISTS idx_raw_products_id ON raw.olist_products (product_id);",
            "CREATE INDEX IF NOT EXISTS idx_raw_products_cat ON raw.olist_products (product_category_name);",
        ),
    ),
    TableSpec(
        table="olist_sellers",
        filename="olist_sellers_dataset.csv",
        columns=(
            "seller_id",
            "seller_zip_code_prefix",
            "seller_city",
            "seller_state",
        ),
        ddl="""
        CREATE TABLE IF NOT EXISTS raw.olist_sellers (
            seller_id TEXT,
            seller_zip_code_prefix TEXT,
            seller_city TEXT,
            seller_state TEXT
        );
        """,
        indexes=(
            "CREATE INDEX IF NOT EXISTS idx_raw_sellers_id ON raw.olist_sellers (seller_id);",
        ),
    ),
    TableSpec(
        table="product_category_name_translation",
        filename="product_category_name_translation.csv",
        columns=(
            "product_category_name",
            "product_category_name_english",
        ),
        ddl="""
        CREATE TABLE IF NOT EXISTS raw.product_category_name_translation (
            product_category_name TEXT,
            product_category_name_english TEXT
        );
        """,
    ),
)

DOWNLOAD_HINT = (
    "Download the Olist Brazilian E-Commerce dataset (CC BY-NC-SA 4.0) from Kaggle:\n"
    "  kaggle datasets download -d olistbr/brazilian-ecommerce -p data/raw --unzip\n"
    "Or download manually from https://www.kaggle.com/datasets/olistbr/brazilian-ecommerce "
    "and extract all 9 CSV files into data/raw/."
)


def validate_data_dir(data_dir: Path) -> list[tuple[TableSpec, Path]]:
    """Verify all 9 required CSV files exist and headers match expected columns."""
    if not data_dir.exists() or not data_dir.is_dir():
        raise FileNotFoundError(
            f"Data directory does not exist: {data_dir}\n\n{DOWNLOAD_HINT}"
        )

    missing: list[str] = []
    resolved: list[tuple[TableSpec, Path]] = []
    for spec in TABLE_SPECS:
        path = data_dir / spec.filename
        if not path.is_file():
            missing.append(spec.filename)
        else:
            resolved.append((spec, path))

    if missing:
        raise FileNotFoundError(
            f"Missing {len(missing)} required CSV file(s) in {data_dir}: "
            f"{', '.join(missing)}\n\n{DOWNLOAD_HINT}"
        )

    for spec, path in resolved:
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            header = next(reader, None)
        if header is None:
            raise ValueError(f"CSV file is empty: {path}")
        if tuple(header) != spec.columns:
            raise ValueError(
                f"Header mismatch in {spec.filename}:\n"
                f"  expected: {list(spec.columns)}\n"
                f"  found:    {header}"
            )

    return resolved


def count_csv_rows(path: Path) -> int:
    """Count logical CSV data rows (excluding header), handling multiline quoted fields."""
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        next(reader, None)  # skip header
        return sum(1 for _ in reader)


def load_all(
    database_url: str,
    data_dir: Path,
    *,
    dedupe_geo: bool = False,
) -> dict[str, tuple[int, int]]:
    """Load all 9 CSVs into schema ``raw`` inside one transaction.

    Returns mapping ``table -> (csv_row_count, db_row_count)``.
    Raises RuntimeError if any non-deduped table row count differs from its CSV.
    """
    import psycopg

    specs_and_paths = validate_data_dir(data_dir)
    csv_counts = {spec.table: count_csv_rows(path) for spec, path in specs_and_paths}

    results: dict[str, tuple[int, int]] = {}
    with psycopg.connect(database_url, autocommit=False) as conn:
        with conn.cursor() as cur:
            cur.execute("CREATE SCHEMA IF NOT EXISTS raw;")
            for spec, _ in specs_and_paths:
                cur.execute(spec.ddl)

            for spec, path in specs_and_paths:
                cur.execute(f"TRUNCATE TABLE raw.{spec.table};")
                col_list = ", ".join(spec.columns)
                copy_sql = (
                    f"COPY raw.{spec.table} ({col_list}) "
                    "FROM STDIN WITH (FORMAT csv, HEADER true, NULL '')"
                )
                with path.open("r", encoding="utf-8-sig", newline="") as f:
                    with cur.copy(copy_sql) as copy:
                        while chunk := f.read(65536):
                            copy.write(chunk)

                if dedupe_geo and spec.table == "olist_geolocation":
                    # Optional deployment-only mode for tight DB storage quotas.
                    # Keeps 1 row per zip prefix (centroid lat/lng, mode city/state).
                    cur.execute(
                        """
                        CREATE TEMP TABLE _geo_dedup ON COMMIT DROP AS
                        SELECT
                            geolocation_zip_code_prefix,
                            AVG(geolocation_lat) AS geolocation_lat,
                            AVG(geolocation_lng) AS geolocation_lng,
                            MODE() WITHIN GROUP (ORDER BY geolocation_city) AS geolocation_city,
                            MODE() WITHIN GROUP (ORDER BY geolocation_state) AS geolocation_state
                        FROM raw.olist_geolocation
                        GROUP BY geolocation_zip_code_prefix;
                        """
                    )
                    cur.execute("TRUNCATE TABLE raw.olist_geolocation;")
                    cur.execute(
                        """
                        INSERT INTO raw.olist_geolocation (
                            geolocation_zip_code_prefix,
                            geolocation_lat,
                            geolocation_lng,
                            geolocation_city,
                            geolocation_state
                        )
                        SELECT * FROM _geo_dedup;
                        """
                    )

            for spec, _ in specs_and_paths:
                for idx_sql in spec.indexes:
                    cur.execute(idx_sql)

            for spec, _ in specs_and_paths:
                cur.execute(f"SELECT COUNT(*) FROM raw.{spec.table};")
                db_count = int(cur.fetchone()[0])
                results[spec.table] = (csv_counts[spec.table], db_count)
                if not (dedupe_geo and spec.table == "olist_geolocation"):
                    if db_count != csv_counts[spec.table]:
                        raise RuntimeError(
                            f"Row count mismatch for raw.{spec.table}: "
                            f"csv={csv_counts[spec.table]}, db={db_count}"
                        )
        conn.commit()

    return results


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Load Olist CSVs into PostgreSQL raw schema.")
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=Path("data/raw"),
        help="Directory containing the 9 Olist CSV files (default: data/raw).",
    )
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL admin URL (defaults to DATABASE_URL_ADMIN env var).",
    )
    parser.add_argument(
        "--dedupe-geo",
        action="store_true",
        help=(
            "Deployment-only mode: collapse raw.olist_geolocation to 1 row per zip prefix "
            "(centroid lat/lng). Never use for profiling or local full-data evaluation."
        ),
    )
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="Validate CSV presence, headers, and row counts without connecting to PostgreSQL.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = parse_args(argv)

    try:
        if args.check_only:
            specs_and_paths = validate_data_dir(args.data_dir)
            print(f"Validated {len(specs_and_paths)} CSV files in {args.data_dir}:")
            for spec, path in specs_and_paths:
                print(f"  {spec.table:35s} {count_csv_rows(path):>10,d} rows  ({spec.filename})")
            return 0

        db_url = args.database_url or os.environ.get("DATABASE_URL_ADMIN")
        if not db_url:
            print(
                "ERROR: DATABASE_URL_ADMIN is not set. Pass --database-url or set it in .env.",
                file=sys.stderr,
            )
            return 2

        results = load_all(db_url, args.data_dir, dedupe_geo=args.dedupe_geo)
        mode_note = " (geolocation deduplicated)" if args.dedupe_geo else " (full raw load)"
        print(f"Loaded raw schema{mode_note}:")
        print(f"  {'table':35s} {'csv_rows':>10s} {'db_rows':>10s}  status")
        for table, (csv_n, db_n) in results.items():
            status = "MATCH" if csv_n == db_n else "DEDUPED"
            print(f"  {table:35s} {csv_n:>10,d} {db_n:>10,d}  {status}")
        return 0
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"ERROR ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
