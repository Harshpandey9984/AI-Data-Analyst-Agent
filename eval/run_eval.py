"""Evaluation runner for Configs A, B, C, D.

Safety gates built into code (never bypassed):
1. Refuses to run on any split containing unapproved questions (``approved != true``).
2. Prints a dollar cost estimate before any live paid API run and refuses to proceed
   without ``--confirm-spend``.
3. Saves raw JSON outputs into ``eval/results/`` for reproducible reporting.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from app.agent.graph import run_agent
from app.agent.llm import create_llm, estimate_cost_usd, TokenUsage
from app.config import Settings, get_settings
from app.db.connection import ReadOnlyDB
from app.schemas import ConfigName
from eval.score import score_item, summarize_scores
from scripts.review_ground_truth import load_jsonl


def assert_all_approved(records: list[dict[str, Any]], split: str) -> None:
    unapproved = [r["id"] for r in records if not r.get("approved", False)]
    if unapproved:
        raise ValueError(
            f"Refusing to run eval on '{split}': {len(unapproved)} unapproved question(s): "
            f"{', '.join(unapproved)}. Review and mark approved: true first."
        )


def estimate_eval_cost_usd(
    n_questions: int,
    config: ConfigName,
    repeats: int,
    settings: Settings,
) -> float:
    """Conservative upper-bound token estimate using verified settings pricing."""
    # Expected average steps/tokens per question by config
    est_profile = {
        "A": (1, 900, 350),
        "B": (4, 3800, 950),
        "C": (5, 5200, 1200),
        "D": (6, 6500, 1500),
    }
    _, avg_in, avg_out = est_profile[config]
    per_q = estimate_cost_usd(
        TokenUsage(input_tokens=avg_in, output_tokens=avg_out),
        settings,
    )
    return round(per_q * n_questions * repeats, 4)


def run_evaluation(
    *,
    split: str,
    config: ConfigName,
    repeats: int,
    settings: Settings,
    confirm_spend: bool = False,
    dry_run: bool = False,
    out_dir: Path = Path("eval/results"),
    llm: Any | None = None,
    db: ReadOnlyDB | None = None,
) -> list[Path]:
    jsonl_path = Path("eval") / f"{split}.jsonl"
    records = load_jsonl(jsonl_path)
    assert_all_approved(records, split)

    est_usd = estimate_eval_cost_usd(len(records), config, repeats, settings)
    print(
        f"Eval plan: split={split} ({len(records)} Qs) | config={config} | repeats={repeats} "
        f"| provider={settings.llm_provider} | model={settings.active_model} | estimated_cost=${est_usd:.4f}"
    )

    if dry_run:
        print("Dry run complete — no API calls made.")
        return []

    if llm is None and not confirm_spend:
        raise RuntimeError(
            f"Refusing live paid API run (estimated ${est_usd:.4f}) without --confirm-spend."
        )

    owns_db = False
    if db is None:
        db = ReadOnlyDB(
            settings.database_url_ro,
            min_size=settings.db_pool_min,
            max_size=settings.db_pool_max,
            timeout_ms=settings.query_timeout_ms,
        )
        owns_db = True

    active_llm = llm if llm is not None else create_llm(settings)
    out_dir.mkdir(parents=True, exist_ok=True)
    saved_paths: list[Path] = []

    try:
        for run_idx in range(1, repeats + 1):
            scored: list[dict[str, Any]] = []
            raw_records: list[dict[str, Any]] = []

            for rec in records:
                expected_sets: list[list[dict[str, Any]]] | None = None
                if rec.get("ground_truth_sql"):
                    gt_res = db.execute_readonly(rec["ground_truth_sql"], max_rows=settings.max_result_rows)
                    expected_sets = [gt_res.rows]
                    for alt_sql in rec.get("accepted_alternatives", []):
                        alt_res = db.execute_readonly(alt_sql, max_rows=settings.max_result_rows)
                        expected_sets.append(alt_res.rows)

                resp = run_agent(
                    rec["question"],
                    llm=active_llm,
                    settings=settings,
                    db=db,
                    config=config,
                )

                actual_rows: list[dict[str, Any]] | None = None
                if resp.status == "answered" and resp.sql:
                    try:
                        act_res = db.execute_readonly(resp.sql, max_rows=settings.max_result_rows)
                        actual_rows = act_res.rows
                    except Exception:
                        actual_rows = None

                pred_dict = resp.model_dump()
                score = score_item(rec, pred_dict, expected_sets, actual_rows)
                scored.append(score)
                raw_records.append({"question": rec, "response": pred_dict, "score": score})

            summary = summarize_scores(scored)
            payload = {
                "split": split,
                "config": config,
                "provider": settings.llm_provider,
                "model": settings.active_model,
                "repeat": run_idx,
                "timestamp_unix": int(time.time()),
                "summary": summary,
                "items": raw_records,
            }
            out_path = out_dir / f"{split}_{config}_run{run_idx}.json"
            out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            saved_paths.append(out_path)
            print(
                f"  Saved {out_path}: acc={summary['answer_accuracy']['k']}/{summary['answer_accuracy']['n']} "
                f"clar={summary['clarification_rate']['k']}/{summary['clarification_rate']['n']} "
                f"ref={summary['refusal_rate']['k']}/{summary['refusal_rate']['n']} "
                f"conf_wrong={summary['confidently_wrong']['k']}/{summary['confidently_wrong']['n']} "
                f"cost=${summary['total_cost_usd']:.4f}"
            )
    finally:
        if owns_db:
            db.close()

    return saved_paths


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Reliable Data Agent evaluation.")
    parser.add_argument("--split", choices=["dev", "test"], required=True)
    parser.add_argument("--config", choices=["A", "B", "C", "D"], required=True)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--confirm-spend", action="store_true")
    parser.add_argument("--out-dir", type=Path, default=Path("eval/results"))
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    args = parse_args(argv)
    settings = get_settings()
    try:
        run_evaluation(
            split=args.split,
            config=args.config,
            repeats=args.repeats,
            settings=settings,
            confirm_spend=args.confirm_spend,
            dry_run=args.dry_run,
            out_dir=args.out_dir,
        )
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
