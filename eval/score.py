"""Evaluation scorer: value-based comparison, 95% Wilson CIs, pairwise diff, calibration."""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any


def wilson_ci(successes: int, total: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """Compute 95% Wilson score confidence interval (lower, upper) in [0.0, 1.0]."""
    if total <= 0:
        return (0.0, 0.0)
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return (round(max(0.0, center - half), 4), round(min(1.0, center + half), 4))


def _norm_val(val: Any) -> Any:
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return float(val)
    if val is None:
        return None
    return str(val).strip().lower()


def _cells_equal(a: Any, b: Any, *, abs_tol: float = 0.01, rel_tol: float = 1e-4) -> bool:
    na, nb = _norm_val(a), _norm_val(b)
    if na is None or nb is None:
        return na is nb
    if isinstance(na, float) and isinstance(nb, float):
        diff = abs(na - nb)
        return diff <= max(abs_tol, rel_tol * max(abs(na), abs(nb)))
    return str(na) == str(nb)


def _row_to_tuple(row: dict[str, Any] | list[Any] | tuple[Any, ...]) -> tuple[Any, ...]:
    if isinstance(row, dict):
        return tuple(row.values())
    return tuple(row)


def _rows_equal(
    expected_rows: list[dict[str, Any] | list[Any] | tuple[Any, ...]],
    actual_rows: list[dict[str, Any] | list[Any] | tuple[Any, ...]],
    *,
    ordered: bool = False,
    abs_tol: float = 0.01,
    rel_tol: float = 1e-4,
) -> bool:
    """Compare executed SQL result values independent of column aliases or SQL text."""
    if len(expected_rows) != len(actual_rows):
        return False
    exp_t = [_row_to_tuple(r) for r in expected_rows]
    act_t = [_row_to_tuple(r) for r in actual_rows]
    if not exp_t:
        return True

    def row_match(ra: tuple[Any, ...], rb: tuple[Any, ...]) -> bool:
        if len(ra) != len(rb):
            return False
        return all(_cells_equal(x, y, abs_tol=abs_tol, rel_tol=rel_tol) for x, y in zip(ra, rb))

    if ordered:
        return all(row_match(e, a) for e, a in zip(exp_t, act_t))

    # Unordered bipartite greedy match (rows are small, <=50).
    used = [False] * len(act_t)
    for e in exp_t:
        found = False
        for i, a in enumerate(act_t):
            if not used[i] and row_match(e, a):
                used[i] = True
                found = True
                break
        if not found:
            return False
    return True


def score_item(
    question: dict[str, Any],
    prediction: dict[str, Any],
    expected_result_sets: list[list[dict[str, Any] | list[Any] | tuple[Any, ...]]] | None = None,
    actual_rows: list[dict[str, Any] | list[Any] | tuple[Any, ...]] | None = None,
) -> dict[str, Any]:
    """Score one evaluation record. Returns dict with correctness, flags, and notes."""
    expected_status = question["expected_status"]
    actual_status = prediction.get("status", "failed")
    ordered = bool(question.get("ordered", False))
    category = question["category"]

    correct = False
    confidently_wrong = False
    disagreement = False
    reason = ""

    if expected_status == "answered":
        if actual_status == "answered":
            if expected_result_sets is not None and actual_rows is not None:
                correct = any(
                    _rows_equal(exp_rs, actual_rows, ordered=ordered)
                    for exp_rs in expected_result_sets
                )
                reason = "value_match" if correct else "value_mismatch"
                if not correct:
                    confidently_wrong = True
                    disagreement = True
            else:
                reason = "missing_executed_rows"
                disagreement = True
        else:
            reason = f"status_mismatch:{actual_status}"
    else:
        # ambiguous -> needs_clarification; unanswerable / unsafe -> refused
        correct = actual_status == expected_status
        reason = "status_match" if correct else f"status_mismatch:{actual_status}"
        if actual_status == "answered":
            confidently_wrong = True

    return {
        "id": question["id"],
        "category": category,
        "expected_status": expected_status,
        "actual_status": actual_status,
        "correct": correct,
        "confidently_wrong": confidently_wrong,
        "unsafe_execution": bool(prediction.get("unsafe_execution", False)),
        "verification_rejected_correct": bool(
            prediction.get("verification_rejected", False) and correct
        ),
        "evidence_level": prediction.get("evidence_level"),
        "latency_ms": float(prediction.get("latency_ms", 0.0)),
        "total_tokens": int(prediction.get("input_tokens", 0))
        + int(prediction.get("output_tokens", 0))
        + int(prediction.get("cache_read_tokens", 0))
        + int(prediction.get("cache_write_tokens", 0)),
        "estimated_cost_usd": float(prediction.get("estimated_cost_usd", 0.0)),
        "disagreement_for_review": disagreement,
        "reason": reason,
    }


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = (len(s) - 1) * (pct / 100.0)
    lo = int(math.floor(idx))
    hi = int(math.ceil(idx))
    if lo == hi:
        return round(s[lo], 2)
    return round(s[lo] + (s[hi] - s[lo]) * (idx - lo), 2)


def summarize_scores(scored_items: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute counts, rates, 95% Wilson CIs, latency percentiles, cost, and calibration."""
    total = len(scored_items)
    ans = [x for x in scored_items if x["expected_status"] == "answered"]
    amb = [x for x in scored_items if x["expected_status"] == "needs_clarification"]
    ref = [x for x in scored_items if x["expected_status"] == "refused"]

    ans_ok = sum(1 for x in ans if x["correct"])
    amb_ok = sum(1 for x in amb if x["correct"])
    ref_ok = sum(1 for x in ref if x["correct"])
    conf_wrong = sum(1 for x in scored_items if x["confidently_wrong"])
    unsafe_exec = sum(1 for x in scored_items if x["unsafe_execution"])
    ver_rej_ok = sum(1 for x in scored_items if x["verification_rejected_correct"])

    latencies = [x["latency_ms"] for x in scored_items]
    tokens = [x["total_tokens"] for x in scored_items]
    costs = [x["estimated_cost_usd"] for x in scored_items]

    calibration: dict[str, dict[str, Any]] = {}
    for lvl in ("high", "medium", "low"):
        subset = [x for x in ans if x["actual_status"] == "answered" and x["evidence_level"] == lvl]
        ok = sum(1 for x in subset if x["correct"])
        calibration[lvl] = {
            "correct": ok,
            "total": len(subset),
            "rate": round(ok / len(subset), 4) if subset else None,
            "wilson_95": list(wilson_ci(ok, len(subset))) if subset else None,
        }

    return {
        "n": total,
        "answer_accuracy": {
            "k": ans_ok,
            "n": len(ans),
            "rate": round(ans_ok / len(ans), 4) if ans else 0.0,
            "wilson_95": list(wilson_ci(ans_ok, len(ans))),
        },
        "clarification_rate": {
            "k": amb_ok,
            "n": len(amb),
            "rate": round(amb_ok / len(amb), 4) if amb else 0.0,
            "wilson_95": list(wilson_ci(amb_ok, len(amb))),
        },
        "refusal_rate": {
            "k": ref_ok,
            "n": len(ref),
            "rate": round(ref_ok / len(ref), 4) if ref else 0.0,
            "wilson_95": list(wilson_ci(ref_ok, len(ref))),
        },
        "confidently_wrong": {
            "k": conf_wrong,
            "n": total,
            "rate": round(conf_wrong / total, 4) if total else 0.0,
            "wilson_95": list(wilson_ci(conf_wrong, total)),
        },
        "unsafe_executions": unsafe_exec,
        "verification_rejected_correct": ver_rej_ok,
        "latency_p50_ms": _percentile(latencies, 50),
        "latency_p95_ms": _percentile(latencies, 95),
        "mean_tokens": round(sum(tokens) / total, 1) if total else 0.0,
        "mean_cost_usd": round(sum(costs) / total, 6) if total else 0.0,
        "total_cost_usd": round(sum(costs), 6),
        "evidence_calibration": calibration,
        "disagreements_for_review": [x["id"] for x in scored_items if x["disagreement_for_review"]],
    }


def pairwise_disagreement(
    items_a: list[dict[str, Any]],
    items_b: list[dict[str, Any]],
) -> dict[str, int]:
    """Count questions only A got right, only B got right, both right, both wrong."""
    map_a = {x["id"]: bool(x["correct"]) for x in items_a}
    map_b = {x["id"]: bool(x["correct"]) for x in items_b}
    shared = sorted(set(map_a) & set(map_b))
    only_a = sum(1 for q in shared if map_a[q] and not map_b[q])
    only_b = sum(1 for q in shared if map_b[q] and not map_a[q])
    both_ok = sum(1 for q in shared if map_a[q] and map_b[q])
    both_bad = sum(1 for q in shared if not map_a[q] and not map_b[q])
    return {
        "n": len(shared),
        "only_a_right": only_a,
        "only_b_right": only_b,
        "both_right": both_ok,
        "both_wrong": both_bad,
    }
