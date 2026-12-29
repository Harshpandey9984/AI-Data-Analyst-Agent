"""Shared pytest fixtures for PostgreSQL role-isolated tests."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import psycopg
from psycopg import sql as pg_sql
import pytest

from scripts.load_data import load_all

FIXTURE_DIR = Path(__file__).parent / "fixtures"
ROLES_SQL = Path(__file__).parent.parent / "scripts" / "create_roles.sql"


def build_role_url(admin_url: str, user: str, password: str) -> str:
    parsed = urlparse(admin_url)
    host = parsed.hostname or "localhost"
    port = f":{parsed.port}" if parsed.port else ""
    return urlunparse((parsed.scheme, f"{user}:{password}@{host}{port}", parsed.path, "", "", ""))


@pytest.fixture(scope="session")
def pg_env() -> dict[str, str]:
    """Load synthetic fixture into TEST_DATABASE_URL_ADMIN and ensure least-privilege roles exist."""
    admin_url = os.environ.get("TEST_DATABASE_URL_ADMIN")
    if not admin_url:
        pytest.skip("TEST_DATABASE_URL_ADMIN not set (run via Docker Postgres)")

    ro_pw = os.environ.get("TEST_AGENT_RO_PASSWORD", "test_ro_pw_123")
    writer_pw = os.environ.get("TEST_APP_WRITER_PASSWORD", "test_writer_pw_123")

    load_all(admin_url, FIXTURE_DIR)

    sql_text = ROLES_SQL.read_text(encoding="utf-8")
    if subprocess.run(["which", "psql"], capture_output=True).returncode == 0:
        subprocess.run(
            [
                "psql",
                admin_url,
                "-v",
                "ON_ERROR_STOP=1",
                "-v",
                f"agent_ro_pw={ro_pw}",
                "-v",
                f"app_writer_pw={writer_pw}",
                "-f",
                str(ROLES_SQL),
            ],
            check=True,
        )
    else:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            with conn.cursor() as cur:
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
        "ro_url": build_role_url(admin_url, "agent_ro", ro_pw),
        "writer_url": build_role_url(admin_url, "app_writer", writer_pw),
    }
