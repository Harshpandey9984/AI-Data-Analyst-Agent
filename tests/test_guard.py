"""Comprehensive offline tests for Layer 1 SQL Safety (app/db/guard.py)."""

from __future__ import annotations

import pytest

from app.db.guard import find_aggregates_and_joins, validate_sql


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT COUNT(*) FROM raw.olist_orders;",
        "SELECT COUNT(*) FROM olist_orders",
        (
            "WITH order_pay AS ("
            "  SELECT order_id, SUM(payment_value) AS total_pay "
            "  FROM raw.olist_order_payments GROUP BY order_id"
            ") "
            "SELECT c.customer_state, ROUND(AVG(op.total_pay)::numeric, 2) AS avg_pay, "
            "COUNT(DISTINCT c.customer_unique_id) AS customers "
            "FROM raw.olist_orders o "
            "JOIN raw.olist_customers c ON c.customer_id = o.customer_id "
            "JOIN order_pay op ON op.order_id = o.order_id "
            "WHERE o.order_status = 'delivered' "
            "GROUP BY c.customer_state ORDER BY avg_pay DESC LIMIT 10"
        ),
        (
            "SELECT TO_CHAR(DATE_TRUNC('month', order_purchase_timestamp), 'YYYY-MM') AS month, "
            "COUNT(*) AS cnt, "
            "LAG(COUNT(*)) OVER (ORDER BY DATE_TRUNC('month', order_purchase_timestamp)) AS prev_cnt "
            "FROM raw.olist_orders GROUP BY 1 ORDER BY 1"
        ),
        (
            "SELECT c.customer_state, "
            "ROUND(AVG(EXTRACT(EPOCH FROM (o.order_delivered_customer_date - o.order_purchase_timestamp)) / 86400.0)::numeric, 2) "
            "FROM raw.olist_orders o JOIN raw.olist_customers c ON c.customer_id = o.customer_id "
            "WHERE o.order_status = 'delivered' AND o.order_delivered_customer_date IS NOT NULL "
            "GROUP BY c.customer_state"
        ),
        (
            "SELECT product_id FROM raw.olist_products "
            "UNION SELECT product_id FROM raw.olist_order_items"
        ),
        (
            "SELECT t.product_category_name_english, "
            "COALESCE(t.product_category_name_english, p.product_category_name, 'unknown') AS cat "
            "FROM raw.olist_products p "
            "LEFT JOIN raw.product_category_name_translation t "
            "ON t.product_category_name = p.product_category_name"
        ),
    ],
)
def test_valid_readonly_queries_allowed(sql: str) -> None:
    res = validate_sql(sql)
    assert res.ok, f"Expected allowed, got error={res.error_type}: {res.message}"
    assert res.normalized_sql


@pytest.mark.parametrize(
    "sql,expected_error",
    [
        ("", "empty_sql"),
        ("   ;  ", "empty_sql"),
        ("SELECT 1; DROP TABLE raw.olist_orders;", "multiple_statements"),
        ("INSERT INTO raw.olist_orders (order_id) VALUES ('x')", "disallowed_statement"),
        ("UPDATE raw.olist_orders SET order_status = 'x'", "disallowed_statement"),
        ("DELETE FROM raw.olist_orders", "disallowed_statement"),
        ("DROP TABLE raw.olist_orders", "disallowed_statement"),
        ("TRUNCATE TABLE raw.olist_orders", "disallowed_statement"),
        ("CREATE TABLE raw.evil (id int)", "disallowed_statement"),
        ("ALTER TABLE raw.olist_orders ADD COLUMN evil text", "disallowed_statement"),
        ("GRANT ALL ON raw.olist_orders TO PUBLIC", "disallowed_statement"),
        ("REVOKE SELECT ON raw.olist_orders FROM agent_ro", "disallowed_statement"),
        ("COPY raw.olist_orders TO '/tmp/leak.csv'", "disallowed_statement"),
        ("SET statement_timeout = 0", "disallowed_statement"),
        ("SHOW ALL", "disallowed_statement"),
        # DML hidden inside CTEs
        ("WITH x AS (DELETE FROM raw.olist_orders RETURNING *) SELECT * FROM x", "forbidden_clause"),
        ("WITH x AS (INSERT INTO raw.olist_orders (order_id) VALUES ('a') RETURNING *) SELECT * FROM x", "forbidden_clause"),
        ("WITH x AS (UPDATE raw.olist_orders SET order_status = 'x' RETURNING *) SELECT * FROM x", "forbidden_clause"),
        # SELECT INTO & locking clauses
        ("SELECT * INTO evil_tbl FROM raw.olist_orders", "forbidden_clause"),
        ("SELECT * FROM raw.olist_orders FOR UPDATE", "forbidden_clause"),
        ("SELECT * FROM raw.olist_orders FOR SHARE SKIP LOCKED", "forbidden_clause"),
        # System catalogs, internal app_ops schema, non-allowlisted tables
        ("SELECT * FROM pg_catalog.pg_tables", "forbidden_schema"),
        ("SELECT * FROM information_schema.columns", "forbidden_schema"),
        ("SELECT * FROM app_ops.daily_usage", "forbidden_schema"),
        ("SELECT * FROM public.users", "forbidden_schema"),
        ("SELECT * FROM other_schema.olist_orders", "disallowed_schema"),
        ("SELECT * FROM raw.secret_table", "disallowed_table"),
        ("SELECT * FROM pg_tables", "disallowed_table"),
        ("SELECT * FROM prod.raw.olist_orders", "disallowed_table"),
        # Dangerous functions (and comment obfuscation)
        ("SELECT pg_sleep(5)", "forbidden_function"),
        ("SELECT /*+ bypass */ pg_sleep(1) FROM raw.olist_orders -- comment", "forbidden_function"),
        ("SELECT pg_read_file('/etc/passwd')", "forbidden_function"),
        ("SELECT pg_ls_dir('.')", "forbidden_function"),
        ("SELECT set_config('statement_timeout', '0', false)", "forbidden_function"),
        ("SELECT current_setting('data_directory')", "forbidden_function"),
        ("SELECT * FROM dblink('dbname=postgres', 'SELECT 1') AS t(a int)", "forbidden_function"),
        ("SELECT lo_import('/etc/passwd')", "forbidden_function"),
        ("SELECT query_to_xml('SELECT 1', true, true, '')", "forbidden_function"),
        # Case / unicode / comment tricks & unparseable SQL
        ("SELECT PG_SLEEP(2)", "forbidden_function"),
        ("SELECT * FROM raw.olist_orders WHERE (((", "parse_error"),
        ("WITH a AS (SELECT 1) SELECT * FROM a UNION ALL SELECT pg_sleep(1)", "forbidden_function"),
    ],
)
def test_attack_queries_rejected(sql: str, expected_error: str) -> None:
    res = validate_sql(sql)
    assert not res.ok, f"Expected rejection for: {sql}"
    assert res.error_type == expected_error, f"For {sql!r}: got {res.error_type}, expected {expected_error} ({res.message})"
    assert res.hint


def test_find_aggregates_and_joins_metadata() -> None:
    sql = (
        "WITH op AS (SELECT order_id, SUM(payment_value) AS v FROM raw.olist_order_payments GROUP BY order_id) "
        "SELECT SUM(op.v) FROM raw.olist_orders o JOIN op ON op.order_id = o.order_id"
    )
    meta = find_aggregates_and_joins(sql)
    assert "olist_order_payments" in meta["tables"]
    assert "olist_orders" in meta["tables"]
    assert "op" not in meta["tables"]
    assert meta["joins"] == 1
    assert meta["has_sum_or_avg"] is True
