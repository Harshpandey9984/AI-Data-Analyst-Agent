"""Layers 2 & 3 SQL Safety: pooled least-privilege execution, timeout, row cap, rollback.

- ReadOnlyDB wraps a bounded psycopg3 ConnectionPool connected as ``agent_ro``.
- Every query validates via ``guard.validate_sql`` (unless explicitly bypassed in tests),
  sets ``LOCAL statement_timeout`` and ``search_path = raw``, fetches ``max_rows + 1``
  to detect truncation, and unconditionally rolls back before returning the connection.
- AppWriterDB wraps a separate ConnectionPool connected as ``app_writer`` strictly for
  ``app_ops`` rate limits, daily spend caps, and request logs.
"""

from __future__ import annotations

import datetime as dt
import decimal
import time
from typing import Any

from app.db.guard import validate_sql
from app.schemas import QueryResult


def _json_safe(val: Any) -> Any:
    if isinstance(val, decimal.Decimal):
        return float(val)
    if isinstance(val, (dt.datetime, dt.date, dt.time)):
        return val.isoformat()
    if isinstance(val, (bytes, bytearray, memoryview)):
        return bytes(val).decode("utf-8", errors="replace")
    return val


class SQLValidationError(ValueError):
    """Raised when Layer 1 AST guard rejects a query."""

    def __init__(self, error_type: str, message: str, hint: str) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.message = message
        self.hint = hint


class RowLimitExceededError(ValueError):
    """Raised when an analysis query exceeds MAX_ANALYSIS_ROWS."""

    def __init__(self, max_rows: int) -> None:
        super().__init__(f"Query returned more than {max_rows} rows (analysis limit).")
        self.max_rows = max_rows


class ReadOnlyDB:
    """Bounded read-only PostgreSQL pool for the agent (role: agent_ro)."""

    def __init__(
        self,
        database_url: str,
        *,
        min_size: int = 1,
        max_size: int = 5,
        timeout_ms: int = 10000,
    ) -> None:
        from psycopg_pool import ConnectionPool

        self.timeout_ms = timeout_ms
        self._pool = ConnectionPool(
            conninfo=database_url.strip(),
            min_size=min_size,
            max_size=max_size,
            timeout=5.0,
            open=True,
            kwargs={"autocommit": False},
        )

    def close(self) -> None:
        self._pool.close()

    def execute_readonly(
        self,
        sql: str,
        *,
        max_rows: int = 50,
        _bypass_guard: bool = False,
    ) -> QueryResult:
        """Execute a single SELECT query with timeout, row cap, and unconditional rollback."""
        sql_to_run = sql
        if not _bypass_guard:
            check = validate_sql(sql)
            if not check.ok or not check.normalized_sql:
                raise SQLValidationError(
                    check.error_type or "validation_failed",
                    check.message or "Query rejected by SQL safety guard.",
                    check.hint or "Submit a single read-only SELECT against schema raw.",
                )
            sql_to_run = check.normalized_sql

        start = time.perf_counter()
        with self._pool.connection() as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(f"SET LOCAL statement_timeout = {int(self.timeout_ms)};")
                    cur.execute("SET LOCAL search_path = raw;")
                    cur.execute(sql_to_run)
                    if cur.description is None:
                        return QueryResult(
                            columns=[],
                            rows=[],
                            row_count=0,
                            truncated=False,
                            duration_ms=round((time.perf_counter() - start) * 1000.0, 2),
                            executed_sql=sql_to_run,
                        )
                    columns = [desc.name for desc in cur.description]
                    raw_rows = cur.fetchmany(max_rows + 1)
                    truncated = len(raw_rows) > max_rows
                    kept = raw_rows[:max_rows]
                    rows = [
                        {col: _json_safe(val) for col, val in zip(columns, row)}
                        for row in kept
                    ]
                    elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
                    return QueryResult(
                        columns=columns,
                        rows=rows,
                        row_count=len(rows),
                        truncated=truncated,
                        duration_ms=elapsed_ms,
                        executed_sql=sql_to_run,
                    )
            finally:
                # Always roll back read-only transactions so connections return clean.
                try:
                    conn.rollback()
                except Exception:
                    pass

    def execute_analysis_query(self, sql: str, *, max_analysis_rows: int = 5000) -> QueryResult:
        """Execute a validated query for pandas/forecast tools; error instead of truncating."""
        result = self.execute_readonly(sql, max_rows=max_analysis_rows)
        if result.truncated:
            raise RowLimitExceededError(max_analysis_rows)
        return result


class AppWriterDB:
    """Separate PostgreSQL pool for app_ops limits and logs (role: app_writer)."""

    def __init__(
        self,
        database_url: str,
        *,
        min_size: int = 1,
        max_size: int = 4,
    ) -> None:
        from psycopg_pool import ConnectionPool

        self._pool = ConnectionPool(
            conninfo=database_url.strip(),
            min_size=min_size,
            max_size=max_size,
            timeout=5.0,
            open=True,
            kwargs={"autocommit": False},
        )

    def close(self) -> None:
        self._pool.close()

    def check_and_increment_rate_limit(
        self,
        ip_hash: str,
        window_start: dt.datetime,
        limit: int,
    ) -> bool:
        """Atomically increment per-IP counter; return True if request is allowed."""
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO app_ops.rate_limits (ip_hash, window_start, request_count)
                    VALUES (%s, %s, 1)
                    ON CONFLICT (ip_hash, window_start)
                    DO UPDATE SET request_count = app_ops.rate_limits.request_count + 1
                    RETURNING request_count;
                    """,
                    (ip_hash, window_start),
                )
                count = int(cur.fetchone()[0])
            conn.commit()
        return count <= limit

    def check_daily_caps(
        self,
        usage_date: dt.date,
        request_cap: int,
        spend_cap_usd: float,
    ) -> tuple[bool, str | None]:
        """Check whether daily request or spend caps have been reached."""
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT request_count, estimated_spend_usd
                    FROM app_ops.daily_usage
                    WHERE usage_date = %s;
                    """,
                    (usage_date,),
                )
                row = cur.fetchone()
            conn.rollback()
        if not row:
            return True, None
        reqs, spend = int(row[0]), float(row[1])
        if reqs >= request_cap:
            return False, f"Daily request cap reached ({reqs}/{request_cap})."
        if spend >= spend_cap_usd:
            return False, f"Daily spend cap reached (${spend:.2f}/${spend_cap_usd:.2f})."
        return True, None

    def record_usage_and_log(
        self,
        *,
        usage_date: dt.date,
        run_id: str,
        config: str,
        model: str,
        status: str,
        steps: int,
        latency_ms: float,
        input_tokens: int,
        output_tokens: int,
        cache_read_tokens: int,
        cache_write_tokens: int,
        estimated_cost_usd: float,
        warnings_json: str,
        errors_json: str,
        tool_calls_json: str,
    ) -> None:
        """Atomically update daily totals and insert one request log record."""
        with self._pool.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO app_ops.daily_usage (usage_date, request_count, estimated_spend_usd)
                    VALUES (%s, 1, %s)
                    ON CONFLICT (usage_date)
                    DO UPDATE SET
                        request_count = app_ops.daily_usage.request_count + 1,
                        estimated_spend_usd = app_ops.daily_usage.estimated_spend_usd + EXCLUDED.estimated_spend_usd;
                    """,
                    (usage_date, estimated_cost_usd),
                )
                cur.execute(
                    """
                    INSERT INTO app_ops.request_logs (
                        run_id, config, model, status, steps, latency_ms,
                        input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
                        estimated_cost_usd, warnings_json, errors_json, tool_calls_json
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s);
                    """,
                    (
                        run_id,
                        config,
                        model,
                        status,
                        steps,
                        latency_ms,
                        input_tokens,
                        output_tokens,
                        cache_read_tokens,
                        cache_write_tokens,
                        estimated_cost_usd,
                        warnings_json,
                        errors_json,
                        tool_calls_json,
                    ),
                )
            conn.commit()
