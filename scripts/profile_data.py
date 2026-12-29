"""Profile the loaded Olist ``raw`` schema and write ``docs/data_quality.md``.

Measures real database anomalies rather than assuming them:
- customer_id vs customer_unique_id cardinality
- multiple payments / reviews per order (fan-out sum inflation)
- order status breakdown and missing delivery dates
- Portuguese category names, missing translations, null categories
- duplicate zip code prefixes in geolocation
- misspelled column names
- sparse boundary months at the start and end of order coverage
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

import psycopg
from dotenv import load_dotenv

EXPECTED_TABLES = (
    "olist_customers",
    "olist_geolocation",
    "olist_orders",
    "olist_order_items",
    "olist_order_payments",
    "olist_order_reviews",
    "olist_products",
    "olist_sellers",
    "product_category_name_translation",
)


def _scalar(cur: psycopg.Cursor[Any], sql: str) -> Any:
    cur.execute(sql)
    row = cur.fetchone()
    return row[0] if row else None


def _rows(cur: psycopg.Cursor[Any], sql: str) -> list[tuple[Any, ...]]:
    cur.execute(sql)
    return list(cur.fetchall())


def collect_profile(database_url: str) -> dict[str, Any]:
    """Query PostgreSQL ``raw`` schema and return measured data-quality metrics."""
    with psycopg.connect(database_url) as conn:
        with conn.cursor() as cur:
            row_counts = {
                t: int(_scalar(cur, f"SELECT COUNT(*) FROM raw.{t};"))
                for t in EXPECTED_TABLES
            }

            # 1. customer_id vs customer_unique_id
            cust_stats = _rows(
                cur,
                """
                SELECT
                    COUNT(*) AS total_rows,
                    COUNT(DISTINCT customer_id) AS distinct_customer_id,
                    COUNT(DISTINCT customer_unique_id) AS distinct_customer_unique_id
                FROM raw.olist_customers;
                """,
            )[0]
            repeat_buyers = int(
                _scalar(
                    cur,
                    """
                    SELECT COUNT(*) FROM (
                        SELECT customer_unique_id
                        FROM raw.olist_customers
                        GROUP BY customer_unique_id
                        HAVING COUNT(*) > 1
                    ) t;
                    """,
                )
            )

            # 2. Multiple payments / reviews / items per order (fan-out traps)
            multi_payments = _rows(
                cur,
                """
                SELECT
                    COUNT(*) AS orders_with_payments,
                    COUNT(*) FILTER (WHERE cnt > 1) AS orders_with_multi_payments,
                    MAX(cnt) AS max_payments_per_order
                FROM (
                    SELECT order_id, COUNT(*) AS cnt
                    FROM raw.olist_order_payments
                    GROUP BY order_id
                ) t;
                """,
            )[0]
            multi_reviews = _rows(
                cur,
                """
                SELECT
                    COUNT(*) AS orders_with_reviews,
                    COUNT(*) FILTER (WHERE cnt > 1) AS orders_with_multi_reviews,
                    MAX(cnt) AS max_reviews_per_order
                FROM (
                    SELECT order_id, COUNT(*) AS cnt
                    FROM raw.olist_order_reviews
                    GROUP BY order_id
                ) t;
                """,
            )[0]
            dup_review_ids = int(
                _scalar(
                    cur,
                    """
                    SELECT COUNT(*) FROM (
                        SELECT review_id
                        FROM raw.olist_order_reviews
                        GROUP BY review_id
                        HAVING COUNT(*) > 1
                    ) t;
                    """,
                )
            )
            fanout_demo = _rows(
                cur,
                """
                WITH true_rev AS (
                    SELECT COALESCE(SUM(payment_value), 0) AS sum_payments
                    FROM raw.olist_order_payments
                ),
                naive_join AS (
                    SELECT COALESCE(SUM(p.payment_value), 0) AS inflated_payments
                    FROM raw.olist_orders o
                    JOIN raw.olist_order_items i ON i.order_id = o.order_id
                    JOIN raw.olist_order_payments p ON p.order_id = o.order_id
                )
                SELECT
                    t.sum_payments,
                    n.inflated_payments,
                    ROUND(
                        CASE WHEN t.sum_payments > 0
                             THEN n.inflated_payments / t.sum_payments
                             ELSE NULL END,
                        4
                    ) AS inflation_factor
                FROM true_rev t CROSS JOIN naive_join n;
                """,
            )[0]
            true_item_total = _rows(
                cur,
                """
                WITH true_items AS (
                    SELECT COALESCE(SUM(price), 0) AS sum_price
                    FROM raw.olist_order_items
                ),
                naive_join AS (
                    SELECT COALESCE(SUM(i.price), 0) AS inflated_price
                    FROM raw.olist_order_items i
                    JOIN raw.olist_order_payments p ON p.order_id = i.order_id
                )
                SELECT
                    t.sum_price,
                    n.inflated_price,
                    ROUND(
                        CASE WHEN t.sum_price > 0
                             THEN n.inflated_price / t.sum_price
                             ELSE NULL END,
                        4
                    ) AS inflation_factor
                FROM true_items t CROSS JOIN naive_join n;
                """,
            )[0]
            orders_without_items = int(
                _scalar(
                    cur,
                    """
                    SELECT COUNT(*)
                    FROM raw.olist_orders o
                    LEFT JOIN raw.olist_order_items i ON i.order_id = o.order_id
                    WHERE i.order_id IS NULL;
                    """,
                )
            )
            orders_without_payments = int(
                _scalar(
                    cur,
                    """
                    SELECT COUNT(*)
                    FROM raw.olist_orders o
                    LEFT JOIN raw.olist_order_payments p ON p.order_id = o.order_id
                    WHERE p.order_id IS NULL;
                    """,
                )
            )

            # 3. Order statuses & missing delivery dates
            status_breakdown = _rows(
                cur,
                """
                SELECT
                    order_status,
                    COUNT(*) AS orders,
                    COUNT(*) FILTER (WHERE order_delivered_customer_date IS NULL) AS missing_delivered_date,
                    COUNT(*) FILTER (WHERE order_approved_at IS NULL) AS missing_approved_at
                FROM raw.olist_orders
                GROUP BY order_status
                ORDER BY orders DESC;
                """,
            )
            delivered_before_purchase = int(
                _scalar(
                    cur,
                    """
                    SELECT COUNT(*)
                    FROM raw.olist_orders
                    WHERE order_delivered_customer_date < order_purchase_timestamp;
                    """,
                )
            )

            # 4. Product categories: Portuguese, missing translations, nulls
            cat_stats = _rows(
                cur,
                """
                SELECT
                    COUNT(*) AS total_products,
                    COUNT(*) FILTER (WHERE product_category_name IS NULL) AS null_category_products,
                    COUNT(DISTINCT product_category_name) AS distinct_pt_categories
                FROM raw.olist_products;
                """,
            )[0]
            untranslated_cats = _rows(
                cur,
                """
                SELECT p.product_category_name, COUNT(*) AS product_count
                FROM raw.olist_products p
                LEFT JOIN raw.product_category_name_translation t
                    ON t.product_category_name = p.product_category_name
                WHERE p.product_category_name IS NOT NULL
                  AND t.product_category_name_english IS NULL
                GROUP BY p.product_category_name
                ORDER BY product_count DESC;
                """,
            )
            sample_pt_cats = _rows(
                cur,
                """
                SELECT p.product_category_name, t.product_category_name_english, COUNT(*) AS products
                FROM raw.olist_products p
                LEFT JOIN raw.product_category_name_translation t
                    ON t.product_category_name = p.product_category_name
                WHERE p.product_category_name IS NOT NULL
                GROUP BY p.product_category_name, t.product_category_name_english
                ORDER BY products DESC
                LIMIT 10;
                """,
            )

            # 5. Geolocation duplicate zip prefixes
            geo_stats = _rows(
                cur,
                """
                SELECT
                    COUNT(*) AS total_rows,
                    COUNT(DISTINCT geolocation_zip_code_prefix) AS distinct_zip_prefixes,
                    ROUND(COUNT(*)::numeric / NULLIF(COUNT(DISTINCT geolocation_zip_code_prefix), 0), 2) AS avg_rows_per_zip
                FROM raw.olist_geolocation;
                """,
            )[0]
            geo_max = int(
                _scalar(
                    cur,
                    """
                    SELECT COALESCE(MAX(cnt), 0)
                    FROM (
                        SELECT COUNT(*) AS cnt
                        FROM raw.olist_geolocation
                        GROUP BY geolocation_zip_code_prefix
                    ) t;
                    """,
                )
            )

            # 6. Misspelled / notable column names from information_schema (admin profiling only)
            prod_cols = [
                r[0]
                for r in _rows(
                    cur,
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'raw' AND table_name = 'olist_products'
                    ORDER BY ordinal_position;
                    """,
                )
            ]
            misspelled_cols = [c for c in prod_cols if "lenght" in c.lower()]

            # 7. Monthly order volume (to expose sparse boundary months)
            monthly_orders = _rows(
                cur,
                """
                SELECT
                    TO_CHAR(DATE_TRUNC('month', order_purchase_timestamp), 'YYYY-MM') AS month,
                    COUNT(*) AS orders,
                    MIN(order_purchase_timestamp)::date AS first_date,
                    MAX(order_purchase_timestamp)::date AS last_date
                FROM raw.olist_orders
                WHERE order_purchase_timestamp IS NOT NULL
                GROUP BY 1
                ORDER BY 1;
                """,
            )
            date_bounds = _rows(
                cur,
                """
                SELECT MIN(order_purchase_timestamp), MAX(order_purchase_timestamp)
                FROM raw.olist_orders;
                """,
            )[0]

    return {
        "row_counts": row_counts,
        "cust_stats": cust_stats,
        "repeat_buyers": repeat_buyers,
        "multi_payments": multi_payments,
        "multi_reviews": multi_reviews,
        "dup_review_ids": dup_review_ids,
        "fanout_demo": fanout_demo,
        "true_item_total": true_item_total,
        "orders_without_items": orders_without_items,
        "orders_without_payments": orders_without_payments,
        "status_breakdown": status_breakdown,
        "delivered_before_purchase": delivered_before_purchase,
        "cat_stats": cat_stats,
        "untranslated_cats": untranslated_cats,
        "sample_pt_cats": sample_pt_cats,
        "geo_stats": geo_stats,
        "geo_max": geo_max,
        "misspelled_cols": misspelled_cols,
        "prod_cols": prod_cols,
        "monthly_orders": monthly_orders,
        "date_bounds": date_bounds,
    }


def render_markdown(profile: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("# Data Quality Report (Measured from `raw` Schema)")
    lines.append("")
    lines.append(
        "> Generated by `scripts/profile_data.py`. Every number below is queried directly "
        "from PostgreSQL; no raw quirks have been silently cleaned."
    )
    lines.append("")

    # Table counts
    lines.append("## 1. Table Row Counts")
    lines.append("")
    lines.append("| Table | Rows |")
    lines.append("|---|---:|")
    for table, count in profile["row_counts"].items():
        lines.append(f"| `raw.{table}` | {count:,} |")
    lines.append("")

    # Customer IDs
    total_c, dist_cid, dist_cuid = profile["cust_stats"]
    lines.append("## 2. `customer_id` vs `customer_unique_id`")
    lines.append("")
    lines.append(f"- Total rows in `raw.olist_customers`: **{total_c:,}**")
    lines.append(f"- Distinct `customer_id`: **{dist_cid:,}** (one per order — NOT a person identifier)")
    lines.append(f"- Distinct `customer_unique_id`: **{dist_cuid:,}** (identifies a unique customer)")
    lines.append(f"- Repeat buyers (`customer_unique_id` with >1 order): **{profile['repeat_buyers']:,}**")
    lines.append("")
    lines.append(
        "**Trap:** Counting `COUNT(DISTINCT customer_id)` counts orders, not unique people. "
        "Always use `customer_unique_id` for unique customer metrics."
    )
    lines.append("")

    # Fan-out traps
    op_ord, op_multi, op_max = profile["multi_payments"]
    rv_ord, rv_multi, rv_max = profile["multi_reviews"]
    sum_pay, inf_pay, pay_fac = profile["fanout_demo"]
    sum_price, inf_price, price_fac = profile["true_item_total"]
    lines.append("## 3. One-to-Many Join Fan-Out Traps")
    lines.append("")
    lines.append(
        f"- **Payments:** {op_multi:,} of {op_ord:,} orders have >1 payment row "
        f"(max **{op_max}** payments per order)."
    )
    lines.append(
        f"- **Reviews:** {rv_multi:,} of {rv_ord:,} orders have >1 review row "
        f"(max **{rv_max}** reviews per order); **{profile['dup_review_ids']:,}** duplicate `review_id` values."
    )
    lines.append(f"- **Orders with no items:** **{profile['orders_without_items']:,}**")
    lines.append(f"- **Orders with no payments:** **{profile['orders_without_payments']:,}**")
    lines.append("")
    lines.append("### Measured Inflation From Naive Joins")
    lines.append("")
    lines.append("| Metric | True Sum (single table) | Naive Join Sum | Inflation Factor |")
    lines.append("|---|---:|---:|---:|")
    lines.append(f"| `SUM(payment_value)` (joined `orders × items × payments`) | {sum_pay:,.2f} | {inf_pay:,.2f} | **{pay_fac}×** |")
    lines.append(f"| `SUM(price)` (joined `items × payments`) | {sum_price:,.2f} | {inf_price:,.2f} | **{price_fac}×** |")
    lines.append("")
    lines.append(
        "**Rule:** Aggregate each one-to-many child table (`olist_order_items`, "
        "`olist_order_payments`, `olist_order_reviews`) to `order_id` grain inside a CTE "
        "before joining across them."
    )
    lines.append("")

    # Order status & missing delivery dates
    lines.append("## 4. Order Statuses & Missing Delivery Dates")
    lines.append("")
    lines.append("| `order_status` | Orders | Missing `order_delivered_customer_date` | Missing `order_approved_at` |")
    lines.append("|---|---:|---:|---:|")
    for status, cnt, miss_del, miss_app in profile["status_breakdown"]:
        lines.append(f"| `{status}` | {cnt:,} | {miss_del:,} | {miss_app:,} |")
    lines.append("")
    lines.append(
        f"- Orders where `order_delivered_customer_date < order_purchase_timestamp`: "
        f"**{profile['delivered_before_purchase']:,}**"
    )
    lines.append("")

    # Categories
    tot_p, null_p, dist_pt = profile["cat_stats"]
    lines.append("## 5. Product Categories (Portuguese, Missing Translations, Nulls)")
    lines.append("")
    lines.append(f"- Total products: **{tot_p:,}**")
    lines.append(f"- Products with `NULL` `product_category_name`: **{null_p:,}**")
    lines.append(f"- Distinct non-null Portuguese categories: **{dist_pt:,}**")
    lines.append(f"- Categories present in `olist_products` but **missing** English translation: **{len(profile['untranslated_cats'])}**")
    lines.append("")
    if profile["untranslated_cats"]:
        lines.append("| Untranslated Portuguese Category | Products |")
        lines.append("|---|---:|")
        for cat, cnt in profile["untranslated_cats"]:
            lines.append(f"| `{cat}` | {cnt:,} |")
        lines.append("")
    lines.append("### Top 10 Categories (Portuguese vs English)")
    lines.append("")
    lines.append("| Portuguese (`raw.olist_products`) | English (`translation`) | Products |")
    lines.append("|---|---|---:|")
    for pt, en, cnt in profile["sample_pt_cats"]:
        lines.append(f"| `{pt}` | `{en if en is not None else 'NULL (missing)'}` | {cnt:,} |")
    lines.append("")

    # Geolocation
    g_rows, g_zips, g_avg = profile["geo_stats"]
    lines.append("## 6. Duplicate Zip Prefixes in Geolocation")
    lines.append("")
    lines.append(f"- Total rows in `raw.olist_geolocation`: **{g_rows:,}**")
    lines.append(f"- Distinct `geolocation_zip_code_prefix`: **{g_zips:,}**")
    lines.append(f"- Average rows per zip prefix: **{g_avg}** (max **{profile['geo_max']:,}**)")
    lines.append("")
    lines.append(
        "**Trap:** Joining `olist_customers` or `olist_sellers` directly to `raw.olist_geolocation` "
        "on zip prefix massively multiplies rows. Always aggregate geolocation per zip prefix first."
    )
    lines.append("")

    # Misspelled columns
    lines.append("## 7. Misspelled Column Names (Preserved Verbatim)")
    lines.append("")
    if profile["misspelled_cols"]:
        for col in profile["misspelled_cols"]:
            lines.append(f"- `raw.olist_products.{col}` (spelled `lenght`, not `length`)")
    else:
        lines.append("- None detected matching `lenght`.")
    lines.append("")

    # Monthly coverage
    min_dt, max_dt = profile["date_bounds"]
    lines.append("## 8. Date Coverage & Sparse Boundary Months")
    lines.append("")
    lines.append(f"- Purchase timestamp span: **`{min_dt}`** to **`{max_dt}`**")
    lines.append("")
    lines.append("| Month | Orders | First Purchase Date | Last Purchase Date | Note |")
    lines.append("|---|---:|---|---|---|")
    months = profile["monthly_orders"]
    for idx, (ym, cnt, dmin, dmax) in enumerate(months):
        note = ""
        if cnt < 100:
            note = "SPARSE (<100 orders)"
        elif idx == len(months) - 1 and dmax.day < 28:
            note = "PARTIAL MONTH"
        elif idx == 0 and dmin.day > 1:
            note = "PARTIAL MONTH"
        lines.append(f"| `{ym}` | {cnt:,} | {dmin} | {dmax} | {note} |")
    lines.append("")
    lines.append(
        "**Trap:** Boundary months with partial or tiny volume skew monthly trends, MoM percent changes, "
        "and forecasting. Exclude incomplete boundary months from trend/forecast analyses."
    )
    lines.append("")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Profile raw Olist schema -> docs/data_quality.md.")
    parser.add_argument(
        "--database-url",
        default=None,
        help="PostgreSQL URL (defaults to DATABASE_URL_ADMIN env var).",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("docs/data_quality.md"),
        help="Output markdown path (default: docs/data_quality.md).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = parse_args(argv)
    db_url = args.database_url or os.environ.get("DATABASE_URL_ADMIN")
    if not db_url:
        print("ERROR: DATABASE_URL_ADMIN is not set.", file=sys.stderr)
        return 2

    try:
        profile = collect_profile(db_url)
        md = render_markdown(profile)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(md, encoding="utf-8")
        print(f"Wrote data quality report to {args.output} ({len(md)} bytes).")
        return 0
    except psycopg.Error as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
