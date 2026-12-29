"""summary_statistics(query, column) tool — Pandas descriptive statistics (zero LLM math)."""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
from langchain_core.tools import tool

from app.db.connection import ReadOnlyDB, RowLimitExceededError, SQLValidationError
from app.tools.sql import RunContext


def compute_summary_stats(rows: list[dict[str, Any]], column: str) -> dict[str, Any]:
    if not rows:
        return {
            "ok": False,
            "error_type": "empty_result",
            "message": "Query returned 0 rows; cannot compute summary statistics.",
            "hint": "Broaden your WHERE filter and retry.",
        }
    df = pd.DataFrame(rows)
    if column not in df.columns:
        return {
            "ok": False,
            "error_type": "missing_column",
            "message": f"Column '{column}' not found. Available columns: {list(df.columns)}.",
            "hint": "Pass the exact output column name from your SELECT clause.",
        }

    series = pd.to_numeric(df[column], errors="coerce")
    non_null = series.dropna()
    if non_null.empty:
        return {
            "ok": False,
            "error_type": "non_numeric_column",
            "message": f"Column '{column}' has no numeric values.",
            "hint": "Select a numeric column such as price, payment_value, freight_value, or review_score.",
        }

    return {
        "ok": True,
        "column": column,
        "row_count": int(len(df)),
        "non_null_count": int(len(non_null)),
        "null_count": int(series.isna().sum()),
        "mean": round(float(non_null.mean()), 4),
        "median": round(float(non_null.median()), 4),
        "std": round(float(non_null.std(ddof=1)), 4) if len(non_null) > 1 else 0.0,
        "min": round(float(non_null.min()), 4),
        "q25": round(float(non_null.quantile(0.25)), 4),
        "q75": round(float(non_null.quantile(0.75)), 4),
        "max": round(float(non_null.max()), 4),
    }


def build_summary_statistics_tool(db: ReadOnlyDB, ctx: RunContext, *, max_analysis_rows: int = 5000):
    @tool("summary_statistics")
    def summary_statistics(query: str, column: str) -> str:
        """Compute Pandas descriptive statistics for one numeric column (fails cleanly if > MAX_ANALYSIS_ROWS)."""
        try:
            res = db.execute_analysis_query(query, max_analysis_rows=max_analysis_rows)
            ctx.record_query(query, res)
            stats = compute_summary_stats(res.rows, column)
            if stats.get("ok"):
                ctx.stats_calls.append(stats)
            return json.dumps(stats)
        except RowLimitExceededError as exc:
            return json.dumps(
                {
                    "ok": False,
                    "error_type": "analysis_row_limit_exceeded",
                    "message": str(exc),
                    "hint": f"Aggregate or filter the query so it returns at most {max_analysis_rows} rows.",
                }
            )
        except SQLValidationError as exc:
            ctx.errors.append(f"stats_validation:{exc.error_type}")
            return json.dumps(
                {"ok": False, "error_type": exc.error_type, "message": exc.message, "hint": exc.hint}
            )
        except Exception as exc:
            ctx.errors.append(f"stats_exec:{type(exc).__name__}")
            return json.dumps(
                {
                    "ok": False,
                    "error_type": type(exc).__name__,
                    "message": str(exc).splitlines()[0][:300],
                    "hint": "Verify query syntax and column name.",
                }
            )

    return summary_statistics
