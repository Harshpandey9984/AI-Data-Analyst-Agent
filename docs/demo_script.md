# 90-Second Demo Video Script

**[0:00–0:15] Hook (Problem)**
> "Most text-to-SQL demos answer every question confidently—even when they're silently inflating revenue by 27%. I built a data analyst agent on 1.55 million real Olist e-commerce rows that verifies its own claims, asks clarifying questions, and knows when to refuse."

**[0:15–0:35] Real Data-Quality Trap (Show UI + SQL + Trace)**
- Click **"Fan-out revenue (trap)"** in the demo page (`http://localhost:8000`).
- Point to: `get_metric_definitions` → `run_sql` with CTE deduplicating `order_id` before joining `olist_order_payments` → `verify` passing → `evidence: high` (set by code, not the LLM).
- Note the real measured finding: a naive `orders × items × payments` join inflates `SUM(payment_value)` from `16.01M` to `20.31M` (`1.27×`).

**[0:35–0:55] Ambiguity & Refusal (Show Both Outcomes)**
- Click **"Best sellers (ambiguous)"** → `status: needs_clarification` with one specific question & options (no guessing).
- Click **"Profit margin (refuse)"** → `status: refused` (missing COGS/fees — zero hallucinated margin).

**[0:55–1:15] Defense-in-Depth Safety**
- Flash `app/db/guard.py` (`sqlglot` AST allowlist) + `scripts/create_roles.sql` (`agent_ro` read-only role isolated from `app_ops`).
- Explain: "Even when our scripted fake LLM *obeys* a prompt injection inside a review comment, both Layer 1 and PostgreSQL's `agent_ro` role block it."

**[1:15–1:30] Rigorous Eval Harness & Close**
- Show `eval/review_dev.md` (10/10 independent Pandas CSV checks matched Postgres) + frozen 40-question `test.jsonl` (SHA-256 hashed) + A/B/C/D ablation with 95% Wilson CIs and pairwise disagreement matrix.
- Close with GitHub link: `github.com/Harshpandey9984/AI-Data-Analyst-Agent`.
