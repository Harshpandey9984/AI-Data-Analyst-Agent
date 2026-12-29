"""Real PostgreSQL 16 tests for Safety Layers 2 & 3 (roles, timeout, row cap, pool, rollback)."""

from __future__ import annotations

import datetime as dt
import os
import subprocess
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import psycopg
from psycopg import sql as pg_sql
import pytest

from app.db.connection import AppWriterDB, ReadOnlyDB, RowLimitExceededError, SQLValidationError
from scripts.load_data import load_all

FIXTURE_DIR = Path(__file__).parent / "fixtures"
ROLES_SQL = Path(__file__).parent.parent / "scripts" / "create_roles.sql"


def _build_role_url(admin_url: str, user: str, password: str) -> str:
    parsed = urlparse(admin_url)
    host = parsed.hostname or "localhost"
    port = f":{parsed.port}" if parsed.port else ""
    return urlunparse((parsed.scheme, f"{user}:{password}@{host}{port}", parsed.path, "", "", ""))


@pytest.fixture(scope="module")
def pg_env() -> dict[str, str]:
    admin_url = os.environ.get("TEST_DATABASE_URL_ADMIN")
    if not admin_url:
        pytest.skip("TEST_DATABASE_URL_ADMIN not set (run via Docker Postgres)")

    ro_pw = "test_ro_pw_123"
    writer_pw = "test_writer_pw_123"

    # Load tiny synthetic fixture into olist_test
    load_all(admin_url, FIXTURE_DIR)

    # Execute create_roles.sql using psycopg? Notice \gexec is a psql meta-command, so use psql if available
    # or emulate cleanly via psycopg when psql binary isn't in Python image.
    sql_text = ROLES_SQL.read_text(encoding="utf-8")
    if subprocess.run(["which", "psql"], capture_output=True).returncode == 0:
        subprocess.run(
            ["psql", admin_url, "-v", "ON_ERROR_STOP=1", "-v", f"agent_ro_pw={ro_pw}", "-v", f"app_writer_pw={writer_pw}", "-f", str(ROLES_SQL)],
            check=True,
        )
    else:
        # Execute role DDL + exact grants from scripts/create_roles.sql without psql meta-command
        with psycopg.connect(admin_url, autocommit=True) as conn:
            with conn.cursor() as cur:
                # Create tables & locks by stripping \gexec blocks
                ddl_part = sql_text.split("-- Create roles idempotently")[0]
                cur.execute(ddl_part)
                for role, pw in (("agent_ro", ro_pw), ("app_writer", writer_pw)):
                    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s;", (role,))
                    if cur.fetchone() is None:
                        cur.execute(
                            pg_sql.SQL(
                                "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
                            ).format(pg_sql.Identifier(role), pg_sql.Literal(pw))
                        )
                    else:
                        cur.execute(
                            pg_sql.SQL(
                                "ALTER ROLE {} WITH LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT"
                            ).format(pg_sql.Identifier(role), pg_sql.Literal(pw))
                        )
                grants_part = sql_text.split("-- Enforce read-only default")[1]
                cur.execute("-- Enforce read-only default" + grants_part)
                cur.execute(
                    "TRUNCATE TABLE app_ops.daily_usage, app_ops.rate_limits, app_ops.request_logs;"
                )

    return {
        "admin_url": admin_url,
        "ro_url": _build_role_url(admin_url, "agent_ro", ro_pw),
        "writer_url": _build_role_url(admin_url, "app_writer", writer_pw),
    }


def test_agent_ro_role_blocks_all_forbidden_actions_with_parser_bypassed(pg_env: dict[str, str]) -> None:
    db = ReadOnlyDB(pg_env["ro_url"], min_size=1, max_size=2, timeout_ms=2000)
    try:
        # Allowed read works
        res = db.execute_readonly("SELECT COUNT(*) AS n FROM raw.olist_orders", _bypass_guard=True)
        assert res.rows == [{"n": 5}]

        forbidden_sqls = [
            "INSERT INTO raw.olist_orders (order_id) VALUES ('evil')",
            "UPDATE raw.olist_orders SET order_status = 'hacked'",
            "DELETE FROM raw.olist_orders",
            "DROP TABLE raw.olist_orders",
            "CREATE TABLE raw.evil_tbl (id int)",
            "SELECT * FROM app_ops.daily_usage",
            "SELECT * FROM app_ops.request_logs",
            "SELECT pg_read_file('/etc/passwd')",
        ]
        for sql in forbidden_sqls:
            with pytest.raises(psycopg.Error) as exc_info:
                db.execute_readonly(sql, _bypass_guard=True)
            # Confirm Postgres itself rejected (InsufficientPrivilege / ReadOnlySqlTransaction / etc.)
            assert exc_info.value.sqlstate in {"42501", "25006", "0A000", "42883"}, (
                f"Unexpected sqlstate {exc_info.value.sqlstate} for {sql}: {exc_info.value}"
            )

        # Pool remains completely healthy after repeated failures/rollbacks
        after = db.execute_readonly("SELECT COUNT(*) AS n FROM raw.olist_orders")
        assert after.rows == [{"n": 5}]
    finally:
        db.close()


def test_statement_timeout_kills_slow_query(pg_env: dict[str, str]) -> None:
    db = ReadOnlyDB(pg_env["ro_url"], min_size=1, max_size=2, timeout_ms=250)
    try:
        with pytest.raises(psycopg.errors.QueryCanceled):
            db.execute_readonly("SELECT pg_sleep(5)", _bypass_guard=True)
        # Connection still works after rollback
        ok = db.execute_readonly("SELECT 1 AS ok")
        assert ok.rows == [{"ok": 1}]
    finally:
        db.close()


def test_row_cap_and_truncated_flag_and_analysis_limit(pg_env: dict[str, str]) -> None:
    db = ReadOnlyDB(pg_env["ro_url"], min_size=1, max_size=2, timeout_ms=2000)
    try:
        res = db.execute_readonly("SELECT order_id FROM raw.olist_orders ORDER BY order_id", max_rows=3)
        assert res.row_count == 3
        assert res.truncated is True

        full = db.execute_readonly("SELECT order_id FROM raw.olist_orders ORDER BY order_id", max_rows=10)
        assert full.row_count == 5
        assert full.truncated is False

        with pytest.raises(RowLimitExceededError):
            db.execute_analysis_query("SELECT order_id FROM raw.olist_orders", max_analysis_rows=3)

        with pytest.raises(SQLValidationError):
            db.execute_readonly("DROP TABLE raw.olist_orders")
    finally:
        db.close()


def test_app_writer_role_isolated_from_raw_schema(pg_env: dict[str, str]) -> None:
    writer = AppWriterDB(pg_env["writer_url"], min_size=1, max_size=2)
    try:
        now = dt.datetime.now(dt.UTC).replace(tzinfo=None, second=0, microsecond=0)
        assert writer.check_and_increment_rate_limit("ip-test-1", now, limit=2) is True
        assert writer.check_and_increment_rate_limit("ip-test-1", now, limit=2) is True
        assert writer.check_and_increment_rate_limit("ip-test-1", now, limit=2) is False

        today = dt.date.today()
        allowed, reason = writer.check_daily_caps(today, request_cap=10, spend_cap_usd=1.0)
        assert allowed is True and reason is None

        writer.record_usage_and_log(
            usage_date=today,
            run_id="test-run-db-1",
            config="D",
            model="claude-sonnet-5-6",
            status="answered",
            steps=2,
            latency_ms=123.4,
            input_tokens=100,
            output_tokens=50,
            cache_read_tokens=0,
            cache_write_tokens=0,
            estimated_cost_usd=0.0007,
            warnings_json="[]",
            errors_json="[]",
            tool_calls_json="[]",
        )

        # Confirm app_writer CANNOT read raw business tables
        with psycopg.connect(pg_env["writer_url"]) as conn:
            with conn.cursor() as cur:
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    cur.execute("SELECT * FROM raw.olist_orders;")
    finally:
        writer.close()
