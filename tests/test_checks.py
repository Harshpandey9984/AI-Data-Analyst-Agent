"""Unit tests for deterministic verification checks & evidence levels (app/checks/verify.py)."""

from __future__ import annotations

from app.checks.verify import verify_submission
from app.schemas import Claim, QueryResult, SubmitAnswerArgs
from app.tools.sql import RunContext


def _ctx_with_query(sql: str, rows: list[dict], *, truncated: bool = False) -> RunContext:
    ctx = RunContext()
    cols = list(rows[0].keys()) if rows else []
    ctx.record_query(
        sql,
        QueryResult(columns=cols, rows=rows, row_count=len(rows), truncated=truncated, executed_sql=sql),
    )
    return ctx


def test_clean_verified_answer_gets_high_evidence_and_ignores_prose_years() -> None:
    sql = "SELECT ROUND(SUM(payment_value)::numeric, 2) AS total_rev FROM raw.olist_order_payments"
    ctx = _ctx_with_query(sql, [{"total_rev": 16008872.12}])
    sub = SubmitAnswerArgs(
        answer="In 2017–2018, the top 5 orders contributed to total revenue of 16.01 million BRL.",
        sql=sql,
        claims=[
            Claim(label="total_rev", stated_value=16.01, unit="millions", source_sql=sql, row_index=0, column="total_rev")
        ],
    )
    res = verify_submission(sub, ctx)
    assert res.passed is True
    assert res.warnings == []
    assert res.evidence_level == "high"


def test_unexecuted_sql_and_wrong_claim_number_rejected() -> None:
    sql = "SELECT COUNT(*) AS n FROM raw.olist_orders"
    ctx = RunContext()
    sub = SubmitAnswerArgs(answer="There are 500 orders.", sql=sql)
    res = verify_submission(sub, ctx)
    assert res.passed is False
    assert any("not executed" in e for e in res.errors)

    ctx2 = _ctx_with_query(sql, [{"n": 99441}])
    sub2 = SubmitAnswerArgs(
        answer="There are 120000 orders.",
        sql=sql,
        claims=[Claim(label="n", stated_value=120000, source_sql=sql, row_index=0, column="n")],
    )
    res2 = verify_submission(sub2, ctx2)
    assert res2.passed is False
    assert any("mismatch" in e for e in res2.errors)


def test_fanout_join_before_sum_and_raw_geolocation_rejected() -> None:
    sql = (
        "SELECT SUM(p.payment_value) AS rev FROM raw.olist_orders o "
        "JOIN raw.olist_order_items i ON i.order_id = o.order_id "
        "JOIN raw.olist_order_payments p ON p.order_id = o.order_id"
    )
    ctx = _ctx_with_query(sql, [{"rev": 20308134.71}])
    res = verify_submission(SubmitAnswerArgs(answer="Revenue is 20M.", sql=sql), ctx)
    assert res.passed is False
    assert any("fan-out" in e for e in res.errors)

    geo_sql = (
        "SELECT COUNT(*) AS n FROM raw.olist_customers c "
        "JOIN raw.olist_geolocation g ON g.geolocation_zip_code_prefix = c.customer_zip_code_prefix"
    )
    ctx_g = _ctx_with_query(geo_sql, [{"n": 5000000}])
    res_g = verify_submission(SubmitAnswerArgs(answer="Count is 5M.", sql=geo_sql), ctx_g)
    assert res_g.passed is False
    assert any("olist_geolocation" in e for e in res_g.errors)


def test_empty_truncated_coverage_and_sparse_month_warnings_give_medium() -> None:
    sql = "SELECT COUNT(*) AS n FROM raw.olist_orders WHERE order_purchase_timestamp >= '2018-09-01' AND order_purchase_timestamp < '2019-01-01'"
    ctx = _ctx_with_query(sql, [], truncated=True)
    res = verify_submission(SubmitAnswerArgs(answer="No orders.", sql=sql), ctx)
    assert res.passed is True
    assert any("0 rows" in w for w in res.warnings)
    assert any("truncated" in w for w in res.warnings)
    assert any("2018-09" in w for w in res.warnings)
    assert any("outside dataset coverage" in w for w in res.warnings)
    assert res.evidence_level == "medium"


def test_forecast_failing_baseline_assigns_low_evidence() -> None:
    sql = "SELECT '2018-01' AS month, 100 AS val"
    ctx = _ctx_with_query(sql, [{"month": "2018-01", "val": 100}])
    ctx.forecasts.append({"beats_baseline": False, "warnings": ["Did not beat naive baseline."]})
    res = verify_submission(SubmitAnswerArgs(answer="Flat forecast.", sql=sql), ctx)
    assert res.passed is True
    assert res.evidence_level == "low"
