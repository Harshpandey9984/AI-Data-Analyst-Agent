"""Deterministic verification checks & code-assigned evidence level.

No LLM self-confidence scores: the code evaluates objective checks against the
executed SQL AST, tool result ledger, and claim-to-cell citations.
"""

from __future__ import annotations

import re
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from app.schemas import Claim, EvidenceLevel, SubmitAnswerArgs, VerificationResult
from app.tools.sql import RunContext

_FANOUT_CHILD_TABLES = {"olist_order_items", "olist_order_payments", "olist_order_reviews"}
_SPARSE_MONTHS = ("2016-09", "2016-12", "2018-09", "2018-10")
_DATE_LITERAL_RE = re.compile(r"\b(20\d{2})-(0[1-9]|1[0-2])(?:-(0[1-9]|[12]\d|3[01]))?\b")


def _check_claim(claim: Claim, ctx: RunContext) -> str | None:
    """Compare one cited Claim against its exact executed result cell (with unit/rounding tolerance)."""
    res = ctx.lookup_query(claim.source_sql)
    if res is None:
        return f"Claim '{claim.label}' cites SQL that was not successfully executed."
    if claim.row_index >= len(res.rows):
        return (
            f"Claim '{claim.label}' references row_index={claim.row_index}, "
            f"but query returned {len(res.rows)} row(s)."
        )
    row = res.rows[claim.row_index]
    if claim.column not in row:
        return (
            f"Claim '{claim.label}' references missing column '{claim.column}' "
            f"(available: {list(row.keys())})."
        )
    raw_val = row[claim.column]
    try:
        cell_num = float(raw_val)
    except (TypeError, ValueError):
        return f"Claim '{claim.label}' cell {claim.column}={raw_val!r} is not numeric."

    scale = 1.0
    if claim.unit == "thousands":
        scale = 1_000.0
    elif claim.unit == "millions":
        scale = 1_000_000.0

    expected = cell_num / scale
    stated = float(claim.stated_value)

    # Allow rounding consistent with prose formatting (e.g., 16.01M, 1,419,510, 4.25).
    diff = abs(stated - expected)
    abs_tol = 0.55 if abs(expected) >= 100 and float(stated).is_integer() else 0.055
    rel_tol = 0.005  # 0.5% tolerance for abbreviated units like "1.42 million"
    if diff > max(abs_tol, rel_tol * abs(expected)):
        return (
            f"Claim '{claim.label}' mismatch: stated {stated} (unit={claim.unit}), "
            f"expected ~{round(expected, 4)} from raw cell {cell_num}."
        )
    return None


def _detect_fanout_join_before_agg(sql: str) -> list[str]:
    """Flag un-aggregated 1:N child table joins or raw geolocation joins inside a SELECT block."""
    issues: list[str] = []
    try:
        tree = sqlglot.parse_one(sql, dialect="postgres")
    except SqlglotError:
        return issues

    cte_names = {c.alias.lower() for c in tree.find_all(exp.CTE) if c.alias}

    for select in tree.find_all(exp.Select):
        has_sum_or_avg = bool(list(select.find_all(exp.Sum)) or list(select.find_all(exp.Avg)))
        # Collect direct FROM/JOIN table references belonging to THIS SELECT (not nested subqueries).
        direct_tables: list[str] = []
        from_clause = select.args.get("from_")
        if from_clause is not None:
            for t in from_clause.find_all(exp.Table):
                if t.name and t.name.lower() not in cte_names:
                    direct_tables.append(t.name.lower())
        for join in select.args.get("joins") or []:
            join_this = join.this
            if isinstance(join_this, exp.Table) and join_this.name and join_this.name.lower() not in cte_names:
                direct_tables.append(join_this.name.lower())

        unique_direct = set(direct_tables)
        child_hits = sorted(unique_direct & _FANOUT_CHILD_TABLES)
        if has_sum_or_avg and len(child_hits) >= 2:
            issues.append(
                f"Potential one-to-many join fan-out before SUM/AVG: {', '.join(child_hits)} "
                "are joined directly in the same SELECT without pre-aggregating to order_id grain."
            )
        if "olist_geolocation" in unique_direct and len(unique_direct) >= 2:
            issues.append(
                "Direct join to raw.olist_geolocation without pre-aggregating by "
                "geolocation_zip_code_prefix causes massive row multiplication (avg 52.6x)."
            )

    return list(dict.fromkeys(issues))


def _check_date_coverage(sql: str) -> list[str]:
    warnings: list[str] = []
    seen_months: set[str] = set()
    for match in _DATE_LITERAL_RE.finditer(sql):
        ym = f"{match.group(1)}-{match.group(2)}"
        if ym in seen_months:
            continue
        seen_months.add(ym)
        if ym < "2016-09" or ym > "2018-10":
            warnings.append(
                f"Query references date '{ym}' outside dataset coverage (2016-09-04 to 2018-10-17)."
            )
        elif ym == "2016-11":
            warnings.append("Query references '2016-11', which has zero orders in the dataset.")
        elif ym in _SPARSE_MONTHS:
            warnings.append(
                f"Query references sparse/incomplete boundary month '{ym}' (<100 orders)."
            )
    return warnings


def verify_submission(submission: SubmitAnswerArgs, ctx: RunContext) -> VerificationResult:
    """Run all deterministic verification checks and assign evidence level in code."""
    errors: list[str] = []
    warnings: list[str] = []

    # 1. Cited SQL must actually have been executed successfully in this run
    sql_res = ctx.lookup_query(submission.sql)
    if sql_res is None:
        errors.append(
            "Cited SQL was not executed successfully via run_sql/summary_statistics/forecast_trend."
        )
    else:
        if sql_res.row_count == 0:
            warnings.append("Cited SQL returned 0 rows — do not present an empty result as an affirmative fact.")
        if sql_res.truncated:
            warnings.append(
                f"Cited SQL result was truncated at {sql_res.row_count} rows; aggregates or rankings may be incomplete."
            )

    # 2. Claim-to-cell verification (never regex-scan prose for arbitrary numbers like years or 'top 5')
    for claim in submission.claims:
        err = _check_claim(claim, ctx)
        if err:
            errors.append(err)

    # 3. Structural SQL checks: fan-out join before SUM/AVG & raw geolocation join
    fanout_issues = _detect_fanout_join_before_agg(submission.sql)
    errors.extend(fanout_issues)

    # 4. Date coverage & incomplete boundary months
    warnings.extend(_check_date_coverage(submission.sql))

    # 5. Forecast baseline check
    forecast_failed_baseline = False
    for fc in ctx.forecasts:
        warnings.extend(fc.get("warnings", []))
        if not fc.get("beats_baseline", True):
            forecast_failed_baseline = True

    # Deduplicate messages preserving order
    errors = list(dict.fromkeys(errors))
    warnings = list(dict.fromkeys(warnings))

    # Code-assigned evidence level (never model self-report)
    if forecast_failed_baseline:
        evidence: EvidenceLevel = "low"
    elif warnings or submission.assumptions:
        evidence = "medium"
    else:
        evidence = "high"

    return VerificationResult(
        passed=(len(errors) == 0),
        errors=errors,
        warnings=warnings,
        evidence_level=evidence,
    )
