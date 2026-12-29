# Handover: End-to-End Trace, Limitations, Interview Q&As & Resume Bullets

## 1. One Request End-to-End (`POST /ask`)

Example: `"What is the total payment_value across delivered orders that contain at least one health_beauty item?"`

1. **API ingress (`app/main.py`):** Pydantic validates `AskRequest` (`question` ≤ 500 chars).
2. **Limits (`app_writer` role):** Computes SHA-256 prefix of client IP, atomically increments `app_ops.rate_limits`, and checks `app_ops.daily_usage` against `DAILY_REQUEST_CAP` and `DAILY_SPEND_CAP_USD`. Returns clean HTTP 429 on breach.
3. **Graph init (`app/agent/graph.py`):** Builds `RunContext` and Config-D tools (all 8 tools). Calls `build_system_prompt("D")` (includes untrusted-data framing).
4. **LLM step 1 (`agent_node`):** Calls `claude-sonnet-5-6` (no `temperature`, no forced `tool_choice`; adaptive thinking blocks preserved verbatim in `state["messages"]`). Model calls `get_metric_definitions(["revenue"])`.
5. **Tool step 1 (`tools_node`):** Looks up `app/semantic/business.yaml`, returns `revenue` caveats (`1.2686×` fan-out warning). Every `tool_call` gets a matching `ToolMessage`.
6. **LLM step 2 → `run_sql`:** Model writes CTE deduplicating `order_id`s containing `health_beauty` before joining `raw.olist_order_payments`.
7. **Safety Layers 1–3 (`guard.py` + `connection.py`):** `sqlglot` AST validates single `SELECT`, allowlisted tables/functions → `agent_ro` pool runs with `SET LOCAL statement_timeout = 10000` and `search_path = raw`, fetches `max_rows + 1`, rolls back unconditionally. Returns `[{"total_payment_value": 1419509.89}]`.
8. **LLM step 3 → `submit_answer`:** Submits prose answer, exact SQL, assumptions, and `claims` linking `1419509.89` to row 0, column `total_payment_value`.
9. **Deterministic verification (`verify_node` → `app/checks/verify.py`):** Confirms cited SQL succeeded, claim matches cell within rounding/unit tolerance, no un-aggregated 1:N fan-out join, checks coverage/truncation/empty flags. Assigns `evidence_level` (`high` / `medium` / `low`) strictly in code. On 1st fail → retries once; on 2nd fail → returns `failed`.
10. **Logging & response:** Emits one JSON log line (never logs API keys), updates `app_ops.daily_usage` + `app_ops.request_logs` via `app_writer`, returns typed `AskResponse` rendered safely with `textContent` in `app/static/index.html`.

## 2. Known Limitations

- **Live API eval results pending:** `ANTHROPIC_API_KEY` has not been provided yet, so all tests verified offline/Postgres behavior using `FakeBoundLLM`. No live Config A–D accuracy numbers are claimed.
- **Ground-truth approval gate:** `eval/dev.jsonl` and `eval/test.jsonl` remain `approved: false` until manually signed off (prevents accidental unreviewed eval runs).
- **Single-database static schema metadata:** `get_schema` serves curated metadata for the 9 Olist tables (avoids granting `information_schema` access). Adding a new table requires updating `ALLOWED_TABLES` and `TABLE_METADATA`.
- **AST fan-out heuristic:** `_detect_fanout_join_before_agg` catches multi-child 1:N joins inside the same `SELECT` block and raw `olist_geolocation` joins, but cannot prove semantic correctness of arbitrary custom business filters.
- **Linear trend forecasting only:** `forecast_trend` uses OLS linear regression (no seasonality/ARIMA); it explicitly warns and sets `evidence_level = "low"` when it fails to beat a naïve repeat-last baseline.

## 3. 20 Interview Questions & Senior-Level Answers

1. **Why not just prompt the LLM to only run `SELECT` queries?** Prompts are suggestions, not boundaries. Prompt injection inside review text can override instructions. I enforce three layers: `sqlglot` AST allowlist, PostgreSQL `agent_ro` role (the real boundary), and runtime timeout/row-cap/rollback.
2. **Why is `agent_ro` the real boundary instead of `sqlglot`?** Parser discrepancies or dialect edge cases can happen in any static validator. Even with the parser completely bypassed (`_bypass_guard=True`), PostgreSQL rejects DML, DDL, `app_ops` reads, and `pg_read_file` at the engine level.
3. **Why allowlist functions instead of blocklisting `pg_sleep`?** Blocklists always miss one (`dblink`, `lo_import`, `query_to_xml`, `set_config`, `current_setting`). Default-deny allowlisting blocks every unknown `exp.Anonymous` function automatically.
4. **How do you catch DML hidden inside a CTE?** Checking `startswith("SELECT")` fails on `WITH x AS (DELETE ... RETURNING *) SELECT * FROM x`. Walking the full `sqlglot` AST catches `Delete`/`Insert`/`Update`/`Into`/`Lock` nodes anywhere in the tree.
5. **Why separate `app_writer` from `agent_ro`?** If the demo app writes rate limits and daily spend logs using the same DB role as the agent, prompt injection could read other users' logs or disable spend caps. Isolating `app_ops` prevents that.
6. **Why didn't you set `temperature=0`?** On `claude-sonnet-5-6` (API `2026-10-21`+), `temperature`, `top_p`, and `top_k` are deprecated and return HTTP 400. I verified this against current docs and confirmed offline that `ChatAnthropic` 1.9.3 omits them.
7. **Why didn't you force `tool_choice="any"`?** Forced `tool_choice` is restricted under adaptive thinking on newer Claude models. Instead I keep `auto` and handle plain-text replies via a LangGraph nudge edge bounded by `MAX_STEPS=10`.
8. **What breaks in LangGraph with Claude adaptive thinking if you mutate message history?** Anthropic requires signed thinking blocks from previous `AIMessage` turns to stay unmodified and chronologically intact. `AgentState` uses `add_messages` and passes `state["messages"]` verbatim.
9. **What is the biggest data-quality trap in Olist?** Joining `orders × items × payments` naively inflates `SUM(payment_value)` from `16.01M` to `20.31M` (`1.2686×`) because 2,961 orders have multiple payment rows (max 29). Pre-aggregating to `order_id` grain fixes it.
10. **Why is `COUNT(DISTINCT customer_id)` wrong for unique customers?** In Olist, `customer_id` is generated 1-per-order (`99,441` distinct). `customer_unique_id` identifies actual people (`96,096` distinct, `2,997` repeat buyers).
11. **Why not scan the answer prose for every number during verification?** Years (`2017`), `"top 5"`, and ranks trigger false rejections. Structured `claims` link each stated number to `(source_sql, row_index, column, unit)` for deterministic comparison with rounding tolerance.
12. **Why doesn't the model output its own confidence score?** LLM self-reported confidence is poorly calibrated. My code assigns `high` / `medium` / `low` strictly from objective check results, warnings, assumptions, and forecast baseline comparison.
13. **Why is `failed` separate from `refused`?** `refused` is an *intended, correct* outcome for unanswerable or unsafe questions. `failed` means the system hit `MAX_STEPS` or failed verification twice—conflating them hides engineering bugs and inflates refusal accuracy.
14. **Why compare executed SQL result values instead of SQL string/AST equality?** Two completely different valid queries (CTE vs subquery, different aliases) return identical result tables. Value comparison with numeric tolerance evaluates correctness fairly.
15. **Why report Wilson 95% intervals and pairwise disagreement counts?** On 20 dev or 40 test questions, a 5% jump can easily be noise (2 questions). Wilson CIs handle small-`n` proportions accurately, and pairwise counts (`only_A_right` vs `only_B_right`) show real signal.
16. **How do you prevent overfitting prompts to your evaluation?** Split 20 dev / 40 test with identical category mix, freeze `test.jsonl` with a SHA-256 hash (`7A443AD6...`) before tuning, tune strictly on dev, and refuse to run unapproved questions.
17. **Why cross-check ground truth in Pandas?** If you write SQL and trust it without independent verification, a bug in your ground-truth SQL rewards buggy models. Recomputing 10 dev answers directly from raw CSVs caught 0 mismatches and built real trust.
18. **Why keep `forecast_trend` and `summary_statistics` outside the LLM?** LLMs hallucinate floating-point arithmetic and overconfident forecasts. Running Pandas/scikit-learn with a 3-month holdout vs naïve repeat-last ensures honest error reporting.
19. **How do you defend against XSS in the demo page?** `app/static/index.html` never uses `innerHTML` for model or database data—every value goes through `textContent` / `createTextNode`.
20. **How did you handle Windows blocking `psycopg_binary`?** Instead of fighting host Application Control policies, I lazy-imported `psycopg` for offline CLI checks and ran all DB execution/tests inside a pinned Linux `python:3.12-slim` container matching CI and production.

## 4. Resume Bullets (Populate Bracketed Metrics Strictly From `eval/results/`)

> Per Section 15: **do not publish placeholder bullets with invented numbers.** Fill bracketed slots only after running `python -m eval.run_eval --split test --config <A|B|C|D> --repeats 3 --confirm-spend` and generating tables with `eval/report.py`.

- Built a **reliable text-to-SQL AI analyst agent** (`LangGraph`, `Claude Sonnet 5.6`, `PostgreSQL 16`, `FastAPI`) over **1.55M real Olist e-commerce rows** supporting `answered`, `needs_clarification`, and `refused` outcomes instead of hallucinating answers.
- Engineered **3-layer defense-in-depth SQL safety** (`sqlglot` AST allowlist, least-privilege `agent_ro` role isolated from `app_ops` spend/rate-limit tables, timeout/row-cap/rollback), verified against **53 guard & Postgres tests** including indirect prompt injection with a scripted obedient fake LLM (`0` unsafe executions).
- Designed a **semantic layer & deterministic claim verifier** handling real Olist anomalies (measured `1.2686×` join fan-out inflation, `customer_id` vs `customer_unique_id`, sparse boundary months) with code-assigned evidence levels and zero LLM arithmetic (`Pandas`, `scikit-learn` 3-month holdout vs naïve baseline).
- Created a **60-question frozen evaluation harness** (10/10 Pandas CSV cross-checked dev queries, 95% Wilson CIs, pairwise disagreement matrix, spend/approval gates), improving answer accuracy from **`[A%] → [D%]`** and reducing confidently wrong answers from **`[A%] → [D%]`** *(populate from `eval/results/`)*.
