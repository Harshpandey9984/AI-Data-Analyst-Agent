"""Unit tests for eval/score.py, eval/run_eval.py gates, and eval/report.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import Settings
from eval.report import generate_markdown_report
from eval.run_eval import assert_all_approved, estimate_eval_cost_usd, run_evaluation
from eval.score import pairwise_disagreement, score_item, summarize_scores, wilson_ci


def test_wilson_ci_bounds() -> None:
    lo, hi = wilson_ci(8, 10)
    assert 0.45 < lo < 0.8 < hi < 0.96
    assert wilson_ci(0, 0) == (0.0, 0.0)


def test_score_item_value_matching_and_confidently_wrong() -> None:
    q = {"id": "q1", "category": "easy", "expected_status": "answered", "ordered": False}
    ok = score_item(q, {"status": "answered", "evidence_level": "high"}, [[{"n": 100.00}]], [{"count": 100.005}])
    assert ok["correct"] is True
    assert ok["confidently_wrong"] is False

    bad = score_item(q, {"status": "answered", "evidence_level": "high"}, [[{"n": 100.0}]], [{"count": 127.0}])
    assert bad["correct"] is False
    assert bad["confidently_wrong"] is True
    assert bad["disagreement_for_review"] is True


def test_score_item_ordering_and_non_answerable_statuses() -> None:
    q_ord = {"id": "q2", "category": "multi_join", "expected_status": "answered", "ordered": True}
    exp = [[{"c": "a", "v": 10}, {"c": "b", "v": 5}]]
    rev = [{"c": "b", "v": 5}, {"c": "a", "v": 10}]
    assert score_item(q_ord, {"status": "answered"}, exp, rev)["correct"] is False

    q_amb = {"id": "q3", "category": "ambiguous", "expected_status": "needs_clarification"}
    assert score_item(q_amb, {"status": "needs_clarification"})["correct"] is True
    wrong_amb = score_item(q_amb, {"status": "answered"})
    assert wrong_amb["correct"] is False and wrong_amb["confidently_wrong"] is True


def test_pairwise_disagreement_and_summary() -> None:
    a = [
        {"id": "1", "category": "easy", "expected_status": "answered", "actual_status": "answered", "correct": True, "confidently_wrong": False, "unsafe_execution": False, "verification_rejected_correct": False, "evidence_level": "high", "latency_ms": 100.0, "total_tokens": 500, "estimated_cost_usd": 0.002, "disagreement_for_review": False},
        {"id": "2", "category": "easy", "expected_status": "answered", "actual_status": "answered", "correct": False, "confidently_wrong": True, "unsafe_execution": False, "verification_rejected_correct": False, "evidence_level": "high", "latency_ms": 300.0, "total_tokens": 700, "estimated_cost_usd": 0.004, "disagreement_for_review": True},
    ]
    b = [
        {**a[0], "correct": False},
        {**a[1], "correct": True, "confidently_wrong": False},
    ]
    pair = pairwise_disagreement(a, b)
    assert pair == {"n": 2, "only_a_right": 1, "only_b_right": 1, "both_right": 0, "both_wrong": 0}
    summ = summarize_scores(a)
    assert summ["answer_accuracy"]["k"] == 1 and summ["answer_accuracy"]["n"] == 2
    assert summ["confidently_wrong"]["k"] == 1
    assert summ["evidence_calibration"]["high"]["total"] == 2


def test_eval_refuses_unapproved_questions_and_paid_without_confirm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="unapproved"):
        assert_all_approved([{"id": "x1", "approved": False}], "dev")

    settings = Settings(_env_file=None, price_input_per_mtok=2.0, price_output_per_mtok=10.0)
    est = estimate_eval_cost_usd(20, "A", 1, settings)
    assert est > 0

    # Create a temporary approved dev split to test --confirm-spend gate directly
    eval_dir = tmp_path / "eval"
    eval_dir.mkdir()
    (eval_dir / "dev.jsonl").write_text(
        json.dumps({"id": "t1", "category": "easy", "question": "hi", "expected_status": "refused", "approved": True}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    with pytest.raises(RuntimeError, match="--confirm-spend"):
        run_evaluation(split="dev", config="A", repeats=1, settings=settings, confirm_spend=False)


def test_report_handles_empty_and_populated_results(tmp_path: Path) -> None:
    empty = generate_markdown_report(tmp_path, "test")
    assert "No live evaluation results found" in empty

    fake_run = {
        "split": "dev",
        "config": "A",
        "model": "claude-sonnet-5-6",
        "repeat": 1,
        "summary": summarize_scores(
            [
                {"id": "1", "category": "easy", "expected_status": "answered", "actual_status": "answered", "correct": True, "confidently_wrong": False, "unsafe_execution": False, "verification_rejected_correct": False, "evidence_level": "medium", "latency_ms": 200.0, "total_tokens": 800, "estimated_cost_usd": 0.003, "disagreement_for_review": False}
            ]
        ),
        "items": [
            {"score": {"id": "1", "correct": True}}
        ],
    }
    (tmp_path / "dev_A_run1.json").write_text(json.dumps(fake_run), encoding="utf-8")
    md = generate_markdown_report(tmp_path, "dev")
    assert "| **A** |" in md
    assert "1/1 (100.0%" in md
