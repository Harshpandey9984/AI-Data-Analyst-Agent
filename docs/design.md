# Architecture & Design Decisions

## Why This Project Exists

Most text-to-SQL demos answer every question confidently—even on messy schemas, ambiguous phrasing, or missing columns. This agent optimizes for **calibrated reliability**: knowing *when to answer*, *when to ask for clarification*, and *when to refuse*.

## Architecture Decision Records (ADRs)

### ADR-1: Three Intended Outcomes + Separate System Outcome (`failed`)
- `answered`: backed by executed SQL, deterministic verification, and code-assigned evidence level (`high` / `medium` / `low`).
- `needs_clarification`: one specific question back to the user; follow-up is stateless (`original_question` + `clarification`).
- `refused`: data cannot answer (e.g., profit margin) or request is unsafe.
- `failed`: system failure (step limit reached or failed verification twice) — never disguised as a refusal.

### ADR-2: Three-Layer Defense-in-Depth SQL Security
1. **Layer 1 (`app/db/guard.py`):** `sqlglot` PostgreSQL-dialect AST allowlist. Rejects multi-statement inputs, writes/DDL anywhere (including inside CTEs), `SELECT INTO`, locking clauses (`FOR UPDATE`/`FOR SHARE`), system catalogs (`pg_catalog`, `information_schema`), internal operational schema (`app_ops`), non-allowlisted tables, and non-allowlisted functions (`pg_sleep`, `pg_read_file`, `set_config`, `dblink`). Unparseable SQL is rejected by default.
2. **Layer 2 (`scripts/create_roles.sql`):** PostgreSQL `agent_ro` role — the **real** boundary. Non-superuser, `default_transaction_read_only = on`, `SELECT` granted solely on the 9 allowlisted `raw` tables, zero access to `app_ops`.
3. **Layer 3 (`app/db/connection.py`):** `SET LOCAL statement_timeout`, bounded `psycopg_pool`, `max_rows + 1` truncation detection, unconditional `rollback()` after every query.

Rate limits, daily request/spend caps, and request logs use a **separate** `app_writer` role that has zero access to `raw`.

### ADR-3: `claude-sonnet-5-6` API Hygiene
- Verified against late-2026 Anthropic API specs: `temperature`, `top_p`, and `top_k` return **HTTP 400** on Sonnet 5.6; forced `tool_choice` is restricted under adaptive thinking.
- `app/agent/llm.py` omits all sampling parameters and keeps `tool_choice` at default `auto`.
- `app/agent/state.py` preserves `AIMessage` content blocks untouched across LangGraph turns so signed adaptive thinking blocks round-trip cleanly.
- Plain-text responses are nudged back toward a finishing tool rather than forcing `tool_choice`.

### ADR-4: Deterministic Claim Verification (No LLM Self-Confidence)
- `submit_answer` requires structured `claims` linking cited numbers to `(source_sql, row_index, column, unit)`.
- `app/checks/verify.py` verifies exact cells with rounding/unit tolerance—**not** regex-scanning prose (which causes false rejections on years like `2017` or phrases like `"top 5"`).
- Code—not the model—assigns evidence level: `high` (clean pass, zero warnings/assumptions), `medium` (warnings or assumptions), `low` (forecast failed to beat naïve repeat-last baseline).

### ADR-5: Fair Four-Config Ablation (A / B / C / D)
- All four configs share identical SQL safety layers and can clarify or refuse.
- Only `C` and `D` receive `get_metric_definitions`.
- Only `D` runs `verify.py` with a single retry loop.
- `eval/run_eval.py` enforces two hard gates: all questions must be `approved: true`, and live paid API runs require `--confirm-spend` after printing an estimated USD cost.

### ADR-6: Local Windows DLL Constraint vs Docker Python 3.12
- Feasibility check F1 revealed Windows Application Control blocked `psycopg_binary`'s `.pyd` DLL on local Python 3.15.
- Standardizing DB execution and CI on `python:3.12-slim` (Linux) keeps dependencies exact, fast, and identical between local development, CI, and production deployment.
