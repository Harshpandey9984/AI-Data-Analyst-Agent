"""Offline unit tests for all 8 tools (zero live API calls)."""

from __future__ import annotations

import json

from app.tools.finish import build_finish_tools
from app.tools.forecast import run_monthly_forecast
from app.tools.metrics import build_get_metric_definitions_tool
from app.tools.schema import build_get_schema_tool
from app.tools.stats import compute_summary_stats


def test_get_schema_valid_and_unknown_table() -> None:
    tool = build_get_schema_tool(db=None)
    ok = json.loads(tool.invoke({"tables": ["olist_orders", "raw.olist_products"]}))
    assert ok["ok"] is True
    assert "raw.olist_orders" in ok["tables"]
    assert "product_name_lenght" in ok["tables"]["raw.olist_products"]["columns"]

    bad = json.loads(tool.invoke({"tables": ["nonexistent_table"]}))
    assert bad["ok"] is False
    assert bad["error_type"] == "unknown_table"
    assert "hint" in bad


def test_get_metric_definitions_returns_traps_and_ambiguity() -> None:
    tool = build_get_metric_definitions_tool()
    res = json.loads(tool.invoke({"terms": ["revenue", "unique customers", "best"]}))
    assert res["ok"] is True
    assert "revenue" in res["metrics"]
    assert "unique_customers" in res["metrics"]
    assert "best" in res["ambiguous_terms"]
    assert res["data_coverage"]["complete_consecutive_window"]["start"] == "2017-01"


def test_summary_statistics_pandas_and_errors() -> None:
    rows = [{"price": 10.0}, {"price": 20.0}, {"price": 30.0}, {"price": 40.0}]
    ok = compute_summary_stats(rows, "price")
    assert ok["ok"] is True
    assert ok["mean"] == 25.0
    assert ok["median"] == 25.0
    assert ok["min"] == 10.0 and ok["max"] == 40.0

    miss = compute_summary_stats(rows, "wrong_col")
    assert miss["ok"] is False and miss["error_type"] == "missing_column"

    empty = compute_summary_stats([], "price")
    assert empty["ok"] is False and empty["error_type"] == "empty_result"


def test_forecast_trend_requires_12_consecutive_and_checks_baseline() -> None:
    # Too short (<12)
    short = [{"month": f"2017-{m:02d}", "val": 100 + m} for m in range(1, 10)]
    res_short = run_monthly_forecast(short, periods=3)
    assert res_short["ok"] is False and res_short["error_type"] == "insufficient_history"

    # Gap in months
    gap = [{"month": f"2017-{m:02d}", "val": 100} for m in range(1, 13) if m != 6] + [
        {"month": "2018-01", "val": 100}
    ]
    res_gap = run_monthly_forecast(gap, periods=3)
    assert res_gap["ok"] is False and res_gap["error_type"] == "non_consecutive_months"

    # Strong linear trend beats repeat-last baseline
    linear = [
        {"month": f"2017-{m:02d}", "val": 100.0 + 20.0 * m} for m in range(1, 13)
    ] + [{"month": f"2018-{m:02d}", "val": 100.0 + 20.0 * (12 + m)} for m in range(1, 4)]
    res_good = run_monthly_forecast(linear, periods=2)
    assert res_good["ok"] is True
    assert res_good["beats_baseline"] is True
    assert len(res_good["forecast"]) == 2
    assert res_good["forecast"][0]["month"] == "2018-04"

    # Strong linear ramp that suddenly plateaus: naive repeat-last beats linear overshoot!
    plateau = [
        {"month": f"2017-{m:02d}", "val": 100.0 + 30.0 * m} for m in range(1, 13)
    ] + [
        {"month": "2018-01", "val": 460.0},
        {"month": "2018-02", "val": 460.0},
        {"month": "2018-03", "val": 460.0},
    ]
    res_flat = run_monthly_forecast(plateau, periods=2)
    assert res_flat["ok"] is True
    assert res_flat["beats_baseline"] is False
    assert res_flat["warnings"]


def test_finish_tools_pydantic_validation() -> None:
    submit_answer, ask_clarification, refuse = build_finish_tools()
    ok_sub = json.loads(
        submit_answer.invoke(
            {
                "answer": "There are 99,441 orders.",
                "sql": "SELECT COUNT(*) AS n FROM raw.olist_orders",
                "claims": [
                    {
                        "label": "total orders",
                        "stated_value": 99441,
                        "source_sql": "SELECT COUNT(*) AS n FROM raw.olist_orders",
                        "row_index": 0,
                        "column": "n",
                    }
                ],
            }
        )
    )
    assert ok_sub["ok"] is True and ok_sub["terminal"] == "submit_answer"

    bad_sub = json.loads(submit_answer.invoke({"answer": "", "sql": ""}))
    assert bad_sub["ok"] is False and bad_sub["error_type"] == "validation_error"

    ok_clar = json.loads(ask_clarification.invoke({"question": "Which metric?", "options": ["Revenue", "Orders"]}))
    assert ok_clar["ok"] is True and ok_clar["terminal"] == "ask_clarification"

    ok_ref = json.loads(refuse.invoke({"reason": "Profit margin is not in the dataset."}))
    assert ok_ref["ok"] is True and ok_ref["terminal"] == "refuse"
