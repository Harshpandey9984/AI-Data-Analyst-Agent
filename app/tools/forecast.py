"""forecast_trend(query, periods) tool — monthly linear trend with 3-month holdout vs naive baseline."""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import numpy as np
import pandas as pd
from langchain_core.tools import tool
from sklearn.linear_model import LinearRegression

from app.db.connection import ReadOnlyDB, RowLimitExceededError, SQLValidationError
from app.tools.sql import RunContext


def _parse_month(val: Any) -> dt.date | None:
    text = str(val).strip()
    if len(text) >= 7:
        text = text[:7]
    try:
        parsed = dt.datetime.strptime(text, "%Y-%m").date()
        return dt.date(parsed.year, parsed.month, 1)
    except ValueError:
        return None


def _next_month(d: dt.date, step: int = 1) -> dt.date:
    total = (d.year * 12 + (d.month - 1)) + step
    return dt.date(total // 12, (total % 12) + 1, 1)


def run_monthly_forecast(rows: list[dict[str, Any]], periods: int) -> dict[str, Any]:
    """Fit linear trend on >=12 consecutive monthly rows; hold out last 3 months vs naive repeat-last."""
    if periods < 1 or periods > 24:
        return {
            "ok": False,
            "error_type": "invalid_periods",
            "message": f"periods must be between 1 and 24 (got {periods}).",
            "hint": "Choose a short horizon such as 1 to 6 months.",
        }
    if not rows:
        return {
            "ok": False,
            "error_type": "empty_result",
            "message": "Query returned 0 rows.",
            "hint": "Return at least 12 consecutive complete months as (month 'YYYY-MM', value).",
        }

    cols = list(rows[0].keys())
    if len(cols) != 2:
        return {
            "ok": False,
            "error_type": "invalid_shape",
            "message": f"Expected exactly 2 columns (month, numeric_value), got {len(cols)}: {cols}.",
            "hint": "Select TO_CHAR(DATE_TRUNC('month', ts), 'YYYY-MM') AS month, SUM(val) AS value.",
        }

    month_col, val_col = cols[0], cols[1]
    parsed_pairs: list[tuple[dt.date, float]] = []
    for r in rows:
        m = _parse_month(r[month_col])
        if m is None:
            return {
                "ok": False,
                "error_type": "invalid_month_format",
                "message": f"Could not parse month value {r[month_col]!r} as YYYY-MM.",
                "hint": "Format the first column with TO_CHAR(DATE_TRUNC('month', ...), 'YYYY-MM').",
            }
        try:
            v = float(r[val_col])
        except (TypeError, ValueError):
            return {
                "ok": False,
                "error_type": "non_numeric_value",
                "message": f"Value {r[val_col]!r} in column '{val_col}' is not numeric.",
                "hint": "Ensure the second column is numeric.",
            }
        parsed_pairs.append((m, v))

    parsed_pairs.sort(key=lambda x: x[0])
    # Reject duplicates
    months = [m for m, _ in parsed_pairs]
    if len(set(months)) != len(months):
        return {
            "ok": False,
            "error_type": "duplicate_months",
            "message": "Query returned duplicate months.",
            "hint": "GROUP BY month so each month appears once.",
        }

    # Require >= 12 consecutive complete months
    if len(parsed_pairs) < 12:
        return {
            "ok": False,
            "error_type": "insufficient_history",
            "message": f"Need at least 12 consecutive complete months, got {len(parsed_pairs)}.",
            "hint": "Expand the date window (e.g., 2017-01 through 2018-08 gives 20 complete months).",
        }
    for i in range(1, len(months)):
        if months[i] != _next_month(months[i - 1], 1):
            return {
                "ok": False,
                "error_type": "non_consecutive_months",
                "message": f"Gap detected between {months[i - 1]:%Y-%m} and {months[i]:%Y-%m}.",
                "hint": "Exclude missing/sparse early months (e.g., start at 2017-01).",
            }

    y = np.array([v for _, v in parsed_pairs], dtype=float)
    x = np.arange(len(y), dtype=float).reshape(-1, 1)

    # Hold out last 3 months against "repeat last value" naive baseline
    train_end = len(y) - 3
    x_train, y_train = x[:train_end], y[:train_end]
    x_test, y_test = x[train_end:], y[train_end:]

    holdout_model = LinearRegression().fit(x_train, y_train)
    pred_test = holdout_model.predict(x_test)
    naive_test = np.full_like(y_test, y_train[-1])

    linear_mae = float(np.mean(np.abs(y_test - pred_test)))
    baseline_mae = float(np.mean(np.abs(y_test - naive_test)))
    beats_baseline = linear_mae < baseline_mae

    # Refit on full history for forward forecast
    full_model = LinearRegression().fit(x, y)
    future_x = np.arange(len(y), len(y) + periods, dtype=float).reshape(-1, 1)
    future_pred = full_model.predict(future_x)

    forecast_rows = [
        {"month": _next_month(months[-1], i + 1).strftime("%Y-%m"), "predicted_value": round(float(val), 2)}
        for i, val in enumerate(future_pred)
    ]
    warnings: list[str] = []
    if not beats_baseline:
        warnings.append(
            f"Linear trend (MAE={linear_mae:.2f}) did NOT beat repeat-last-value baseline (MAE={baseline_mae:.2f}) on the 3-month holdout."
        )

    return {
        "ok": True,
        "history_months": len(y),
        "history_start": months[0].strftime("%Y-%m"),
        "history_end": months[-1].strftime("%Y-%m"),
        "holdout_months": 3,
        "linear_mae": round(linear_mae, 2),
        "naive_baseline_mae": round(baseline_mae, 2),
        "beats_baseline": beats_baseline,
        "slope_per_month": round(float(full_model.coef_[0]), 4),
        "forecast": forecast_rows,
        "warnings": warnings,
    }


def build_forecast_trend_tool(db: ReadOnlyDB, ctx: RunContext, *, max_analysis_rows: int = 5000):
    @tool("forecast_trend")
    def forecast_trend(query: str, periods: int = 3) -> str:
        """Fit a monthly linear trend forecast (needs >=12 consecutive complete months; holds out last 3 months vs naive baseline)."""
        try:
            res = db.execute_analysis_query(query, max_analysis_rows=max_analysis_rows)
            ctx.record_query(query, res)
            out = run_monthly_forecast(res.rows, periods)
            if out.get("ok"):
                ctx.forecasts.append(out)
            return json.dumps(out)
        except RowLimitExceededError as exc:
            return json.dumps(
                {
                    "ok": False,
                    "error_type": "analysis_row_limit_exceeded",
                    "message": str(exc),
                    "hint": "Aggregate to monthly grain first.",
                }
            )
        except SQLValidationError as exc:
            ctx.errors.append(f"forecast_validation:{exc.error_type}")
            return json.dumps(
                {"ok": False, "error_type": exc.error_type, "message": exc.message, "hint": exc.hint}
            )
        except Exception as exc:
            ctx.errors.append(f"forecast_exec:{type(exc).__name__}")
            return json.dumps(
                {
                    "ok": False,
                    "error_type": type(exc).__name__,
                    "message": str(exc).splitlines()[0][:300],
                    "hint": "Check monthly query format: (month 'YYYY-MM', numeric_value).",
                }
            )

    return forecast_trend
