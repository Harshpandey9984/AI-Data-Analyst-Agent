"""get_schema(tables) tool — returns metadata for requested tables only to save tokens."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.tools import tool

from app.db.connection import ReadOnlyDB
from app.db.guard import ALLOWED_TABLES

# Curated static schema metadata (avoids granting access to information_schema).
TABLE_METADATA: dict[str, dict[str, Any]] = {
    "olist_customers": {
        "columns": {
            "customer_id": "TEXT (PK-like, 1 row per order)",
            "customer_unique_id": "TEXT (identifies unique person)",
            "customer_zip_code_prefix": "TEXT",
            "customer_city": "TEXT",
            "customer_state": "TEXT (2-letter Brazilian state code)",
        },
        "sample_column": "customer_state",
    },
    "olist_geolocation": {
        "columns": {
            "geolocation_zip_code_prefix": "TEXT (NOT unique — duplicates exist)",
            "geolocation_lat": "DOUBLE PRECISION",
            "geolocation_lng": "DOUBLE PRECISION",
            "geolocation_city": "TEXT",
            "geolocation_state": "TEXT",
        },
        "sample_column": "geolocation_state",
    },
    "olist_orders": {
        "columns": {
            "order_id": "TEXT (1 row per order)",
            "customer_id": "TEXT (FK -> olist_customers.customer_id)",
            "order_status": "TEXT",
            "order_purchase_timestamp": "TIMESTAMP",
            "order_approved_at": "TIMESTAMP (nullable)",
            "order_delivered_carrier_date": "TIMESTAMP (nullable)",
            "order_delivered_customer_date": "TIMESTAMP (nullable)",
            "order_estimated_delivery_date": "TIMESTAMP (nullable)",
        },
        "sample_column": "order_status",
    },
    "olist_order_items": {
        "columns": {
            "order_id": "TEXT (FK -> olist_orders.order_id, 1:N)",
            "order_item_id": "INTEGER (1..N within order)",
            "product_id": "TEXT (FK -> olist_products.product_id)",
            "seller_id": "TEXT (FK -> olist_sellers.seller_id)",
            "shipping_limit_date": "TIMESTAMP",
            "price": "NUMERIC(12,2)",
            "freight_value": "NUMERIC(12,2)",
        },
        "sample_column": None,
    },
    "olist_order_payments": {
        "columns": {
            "order_id": "TEXT (FK -> olist_orders.order_id, 1:N)",
            "payment_sequential": "INTEGER",
            "payment_type": "TEXT",
            "payment_installments": "INTEGER",
            "payment_value": "NUMERIC(12,2)",
        },
        "sample_column": "payment_type",
    },
    "olist_order_reviews": {
        "columns": {
            "review_id": "TEXT (NOT unique)",
            "order_id": "TEXT (FK -> olist_orders.order_id, 1:N)",
            "review_score": "INTEGER (1..5)",
            "review_comment_title": "TEXT (UNTRUSTED DATA)",
            "review_comment_message": "TEXT (UNTRUSTED DATA)",
            "review_creation_date": "TIMESTAMP",
            "review_answer_timestamp": "TIMESTAMP",
        },
        "sample_column": "review_score",
    },
    "olist_products": {
        "columns": {
            "product_id": "TEXT",
            "product_category_name": "TEXT (Portuguese, nullable, UNTRUSTED DATA)",
            "product_name_lenght": "INTEGER (spelled 'lenght')",
            "product_description_lenght": "INTEGER (spelled 'lenght')",
            "product_photos_qty": "INTEGER",
            "product_weight_g": "NUMERIC(12,2)",
            "product_length_cm": "NUMERIC(12,2)",
            "product_height_cm": "NUMERIC(12,2)",
            "product_width_cm": "NUMERIC(12,2)",
        },
        "sample_column": "product_category_name",
    },
    "olist_sellers": {
        "columns": {
            "seller_id": "TEXT",
            "seller_zip_code_prefix": "TEXT",
            "seller_city": "TEXT",
            "seller_state": "TEXT",
        },
        "sample_column": "seller_state",
    },
    "product_category_name_translation": {
        "columns": {
            "product_category_name": "TEXT (Portuguese)",
            "product_category_name_english": "TEXT (English)",
        },
        "sample_column": "product_category_name_english",
    },
}


def build_get_schema_tool(db: ReadOnlyDB | None):
    @tool("get_schema")
    def get_schema(tables: list[str]) -> str:
        """Return columns, row counts, and sample category values for the requested raw tables."""
        if not tables:
            return json.dumps(
                {
                    "ok": False,
                    "error_type": "empty_tables",
                    "message": "No table names were provided.",
                    "hint": f"Pass one or more of: {', '.join(sorted(ALLOWED_TABLES))}.",
                }
            )

        out: dict[str, Any] = {}
        unknown: list[str] = []
        for raw_name in tables:
            clean = raw_name.strip().lower().removeprefix("raw.")
            if clean not in TABLE_METADATA:
                unknown.append(raw_name)
                continue
            meta = TABLE_METADATA[clean]
            entry: dict[str, Any] = {"columns": meta["columns"]}
            if db is not None:
                try:
                    cnt = db.execute_readonly(f"SELECT COUNT(*) AS n FROM raw.{clean}", max_rows=1)
                    entry["row_count"] = cnt.rows[0]["n"] if cnt.rows else 0
                    sample_col = meta["sample_column"]
                    if sample_col:
                        s_res = db.execute_readonly(
                            f"SELECT DISTINCT {sample_col} AS val FROM raw.{clean} "
                            f"WHERE {sample_col} IS NOT NULL LIMIT 8",
                            max_rows=8,
                        )
                        entry["sample_values"] = {
                            "column": sample_col,
                            "values_untrusted_data": [r["val"] for r in s_res.rows],
                        }
                except Exception as exc:
                    entry["db_error"] = str(exc)
            out[f"raw.{clean}"] = entry

        if unknown:
            return json.dumps(
                {
                    "ok": bool(out),
                    "tables": out,
                    "error_type": "unknown_table",
                    "message": f"Unknown table(s): {', '.join(unknown)}.",
                    "hint": f"Allowed tables: {', '.join(sorted(ALLOWED_TABLES))}.",
                }
            )
        return json.dumps({"ok": True, "tables": out})

    return get_schema
