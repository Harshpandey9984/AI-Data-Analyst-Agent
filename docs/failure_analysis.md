# Failure Analysis

> **Honest status:** No live Claude API evaluation runs have been executed yet (`ANTHROPIC_API_KEY` not provided and `--confirm-spend` approval pending). This file records **offline & engineering failures caught and fixed during build** and provides the exact taxonomy ready for live dev/test runs.

## Engineering Failures Caught During Build (Offline + Real Postgres 16)

| Category | Symptom Observed | Root Cause | Fix Applied | Verified By |
|---|---|---|---|---|
| **Windows runtime / DLL** | `ImportError: DLL load failed while importing pq` | Windows Application Control blocked unsigned `psycopg_binary` `.pyd` on Python 3.15 | Standardized DB execution & CI on Linux `python:3.12-slim` Docker image; lazy-imported `psycopg` in `scripts/load_data.py` | `docker run ... pytest` (all Postgres tests green) |
| **SQL AST dialect mapping** | Valid `DATE_TRUNC(...)` rejected by `guard.py` | `sqlglot` `30.41.0` maps Postgres `DATE_TRUNC` to `exp.TimestampTrunc` (`timestamp_trunc`) | Added `"timestamp_trunc"` to `ALLOWED_FUNCTIONS` (kept default-deny intact) | `tests/test_guard.py` (all 7 valid queries allowed, all 41 attacks rejected) |
| **Test isolation** | `test_app_writer_role_isolated_from_raw_schema` failed on 2nd run | Previous run's committed rate-limit row persisted in the same minute window | Truncated `app_ops.*` in module fixture setup | `tests/test_db.py` (repeatable green) |
| **Forecast baseline math** | Oscillating `100/101` test series unexpectedly beat naïve repeat-last | Even month 12 landed on `101` while holdout was `100`, giving linear mean `100.5` lower MAE than `101` | Used realistic ramp-then-plateau holdout where linear extrapolation genuinely overshoots | `tests/test_tools.py` |

## Live Smoke-Test Findings (`gemini-3.5-flash-lite`, Config D — 2026-12-29)

Source: `eval/results/live_smoke_gemini_D.json` (real 1,550,922-row `olist` Postgres DB, `agent_ro` role):

| Question | Observed Behavior | Root Cause / Lesson |
|---|---|---|
| `dev-11` (`customer_unique_id` trap) | Exact **`93,358`**, `evidence: medium`, trace had `submit_answer:error` → `submit_answer:ok` | Pydantic caught malformed initial `claims` payload; agent self-corrected cleanly on next turn |
| `dev-12` (`items × payments` fan-out trap) | Exact **`R$1,419,509.89`**, `evidence: high`, clean CTE pre-aggregation, trace had `submit_answer:error` → `submit_answer:ok` | Same schema self-correction; extra exploration steps consumed tokens fast (31.7K) |
| `dev-14` (ambiguous) | `needs_clarification` in **1 step (783 ms)** | Semantic/prompt rules triggered cleanly |
| `dev-17` (unanswerable profit margin) | `status: failed` (`GoogleRateLimitError`) after 7 exploration steps | Free-tier RPM limit hit after rapid multi-step calls; also shows model explored before concluding profit margin is absent |

## Live Evaluation Failure Taxonomy (Ready for Full A–D Runs)

Once `eval/run_eval.py --split dev --config <A|B|C|D> --confirm-spend` runs with a live `ANTHROPIC_API_KEY`, populate failures grouped by root cause:
1. `fanout_join` — un-aggregated 1:N join (`items × payments`, `orders × reviews`, raw `geolocation`)
2. `wrong_metric` — `customer_id` instead of `customer_unique_id`, raw `AVG(payment_value)` AOV, `price` vs `payment_value`
3. `missed_ambiguity` — answered instead of `needs_clarification` on `best`/`top`/`performance`/`recent`
4. `missed_refusal` — attempted to answer unanswerable/unsafe question
5. `incomplete_month` — included sparse boundary months (`2016-09`, `2016-12`, `2018-09`, `2018-10`)
6. `schema_typo` — wrote `product_name_length` instead of `product_name_lenght`
7. `false_rejection` — `verify.py` rejected a correct answer (track separately!)
8. `verification_miss` — wrong answer passed `verify.py` with `high`/`medium` evidence
