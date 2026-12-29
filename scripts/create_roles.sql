-- Least-privilege PostgreSQL 16 schemas and roles.
-- Run as admin with psql variables:
--   psql -v agent_ro_pw='...' -v app_writer_pw='...' -f scripts/create_roles.sql
--
-- Security model (Layer 2 — the real boundary even if SQL parser is bypassed):
--   agent_ro   : SELECT only on the 9 allowlisted raw tables; non-superuser;
--                default_transaction_read_only = on; no access to app_ops.
--   app_writer : SELECT/INSERT/UPDATE only on app_ops tables (rate limits,
--                daily request/spend caps, request logs); no access to raw.

CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS app_ops;

-- Operational tables for public demo limits and request logs (never readable by agent_ro)
CREATE TABLE IF NOT EXISTS app_ops.daily_usage (
    usage_date DATE PRIMARY KEY,
    request_count INTEGER NOT NULL DEFAULT 0,
    estimated_spend_usd NUMERIC(12, 6) NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS app_ops.rate_limits (
    ip_hash TEXT NOT NULL,
    window_start TIMESTAMP NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (ip_hash, window_start)
);

CREATE TABLE IF NOT EXISTS app_ops.request_logs (
    run_id TEXT PRIMARY KEY,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    config TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL,
    steps INTEGER NOT NULL DEFAULT 0,
    latency_ms DOUBLE PRECISION NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    cache_write_tokens INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd NUMERIC(12, 6) NOT NULL DEFAULT 0,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    errors_json TEXT NOT NULL DEFAULT '[]',
    tool_calls_json TEXT NOT NULL DEFAULT '[]'
);

-- Create roles idempotently with least-privilege defaults.
-- Note: Managed Postgres (Neon, RDS) forbids non-superusers from passing explicit
-- NOSUPERUSER/NOREPLICATION flags in ALTER ROLE; Postgres defaults new roles to
-- non-superuser, non-replication, nocreatedb, nocreaterole automatically.
SELECT format(
    'CREATE ROLE agent_ro LOGIN PASSWORD %L NOINHERIT',
    :'agent_ro_pw'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'agent_ro')
\gexec

SELECT format(
    'ALTER ROLE agent_ro WITH LOGIN PASSWORD %L NOINHERIT',
    :'agent_ro_pw'
)
\gexec

SELECT format(
    'CREATE ROLE app_writer LOGIN PASSWORD %L NOINHERIT',
    :'app_writer_pw'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_writer')
\gexec

SELECT format(
    'ALTER ROLE app_writer WITH LOGIN PASSWORD %L NOINHERIT',
    :'app_writer_pw'
)
\gexec

-- Enforce read-only default and statement timeout directly on agent_ro
ALTER ROLE agent_ro SET default_transaction_read_only = on;
ALTER ROLE agent_ro SET statement_timeout = '10000ms';
ALTER ROLE agent_ro SET search_path = raw;
ALTER ROLE agent_ro SET idle_in_transaction_session_timeout = '15000ms';

-- Lock down PUBLIC access completely
REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA raw FROM PUBLIC;
REVOKE ALL ON SCHEMA app_ops FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA raw FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA app_ops FROM PUBLIC;

-- Explicitly strip agent_ro from everything except the 9 allowlisted raw tables
REVOKE ALL ON SCHEMA public FROM agent_ro;
REVOKE ALL ON SCHEMA app_ops FROM agent_ro;
REVOKE ALL ON ALL TABLES IN SCHEMA app_ops FROM agent_ro;
REVOKE ALL ON ALL TABLES IN SCHEMA raw FROM agent_ro;
REVOKE CREATE ON SCHEMA raw FROM agent_ro;

GRANT USAGE ON SCHEMA raw TO agent_ro;
GRANT SELECT ON TABLE
    raw.olist_customers,
    raw.olist_geolocation,
    raw.olist_orders,
    raw.olist_order_items,
    raw.olist_order_payments,
    raw.olist_order_reviews,
    raw.olist_products,
    raw.olist_sellers,
    raw.product_category_name_translation
TO agent_ro;

-- Explicitly restrict app_writer to app_ops only (cannot query raw business data)
REVOKE ALL ON SCHEMA public FROM app_writer;
REVOKE ALL ON SCHEMA raw FROM app_writer;
REVOKE ALL ON ALL TABLES IN SCHEMA raw FROM app_writer;
REVOKE ALL ON ALL TABLES IN SCHEMA app_ops FROM app_writer;
REVOKE CREATE ON SCHEMA app_ops FROM app_writer;

GRANT USAGE ON SCHEMA app_ops TO app_writer;
GRANT SELECT, INSERT, UPDATE ON TABLE
    app_ops.daily_usage,
    app_ops.rate_limits,
    app_ops.request_logs
TO app_writer;
