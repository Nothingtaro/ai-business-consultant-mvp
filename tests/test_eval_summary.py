"""The results summary in scripts/run_v2_eval.py, offline: tables from run
directories, saved judge verdicts, routing accuracy, and that only reports
with a memo are sent to the judge."""

from __future__ import annotations

import json

import scripts.run_eval_harness as harness
from core.demo_runs import save_demo_run
from core.schemas import (
    BusinessInput,
    CriticOutput,
    ExecutiveMemoOutput,
    FinalConsultingReport,
    RunUsage,
    StepUsage,
)
from scripts import run_v2_eval as ev

BRIEF = BusinessInput(problem="Should we launch?", budget="USD 1M", geography="Thailand",
                      target_customers="SMEs", constraints="12 months", expected_output="Go / no-go")


def _report(cost: float, memo: bool = False) -> FinalConsultingReport:
    steps = [StepUsage(step_key="router", step_title="Routing", model="claude-haiku-5-5", cost_usd=cost / 2),
             StepUsage(step_key="advisor", step_title="Answer", model="claude-haiku-5-5", cost_usd=cost / 2)]
    return FinalConsultingReport(
        business_input=BRIEF, usage=RunUsage(steps=steps),
        executive_memo=ExecutiveMemoOutput(recommendation="Pilot first.", financial_implications="n/a") if memo else None,
    )


def _run(directory, name, cost, intent, mode, steps, wall, memo=False):
    save_demo_run(name, _report(cost, memo), directory=directory / "runs")
    (directory / "metrics").mkdir(parents=True, exist_ok=True)
    metrics = {"name": name, "status": "done", "wall_seconds": wall, "mode": mode, "steps": steps, "intent": intent}
    (directory / "metrics" / f"{name}.json").write_text(json.dumps(metrics), encoding="utf-8")


def test_the_summary_groups_runs_by_request_type(tmp_path):
    _run(tmp_path, "Churn benchmark", 0.002, "general_question", "single", ["advisor"], 10)
    _run(tmp_path, "KPI question", 0.004, "general_question", "single", ["advisor"], 14)
    _run(tmp_path, "Market entry", 0.05, "complex_problem", "full", ["problem_framing", "executive_memo"], 220, memo=True)
    (tmp_path / "metrics" / "Broken.json").write_text(json.dumps(
        {"name": "Broken", "status": "failed", "wall_seconds": 3, "error": "x"}), encoding="utf-8")
    (tmp_path / "judge-claude-haiku-5-5.json").write_text(json.dumps(
        {"model": "claude-haiku-5-5", "verdicts": {"Market entry": {"overall_score": 3}}}), encoding="utf-8")
    routing = [
        {"name": "Churn benchmark", "expected": "general_question", "got": "general_question", "mode": "single",
         "exact": True, "acceptable": True, "under": [], "over": []},
        {"name": "Market entry", "expected": "complex_problem", "got": "problem_solving", "mode": "selective",
         "exact": False, "acceptable": True, "under": [], "over": ["capacity_model"]},
    ]

    text = ev.summary_markdown([tmp_path], routing)

    assert "| general_question | single | 2 | 1 | $0.0030 ($0.0020–$0.0040) | 12 s (10 s–14 s) |" in text
    assert "| complex_problem | full | 1 | 2 | $0.0500 | 220 s |" in text
    # General questions come before complex problems, whatever the names.
    assert text.index("| general_question | single | 2") < text.index("| complex_problem | full | 1")
    assert "3 of 4 runs completed. Failed: Broken." in text
    assert "| Market entry | complex_problem | full | 2 | 2 | $0.0500 | 220 s | 3 |" in text
    assert "Judge: mean 3.00 over 1 reports" in text
    assert "- Exact intent: 1 of 2" in text and "- Acceptable intent: 2 of 2" in text
    assert "| Market entry | complex_problem | problem_solving | selective | — | capacity_model |" in text


def test_only_reports_with_a_memo_are_judged_and_the_verdicts_are_saved(tmp_path, monkeypatch):
    _run(tmp_path, "Churn benchmark", 0.002, "general_question", "single", ["advisor"], 10)
    _run(tmp_path, "Market entry", 0.05, "complex_problem", "full", ["executive_memo"], 220, memo=True)
    judged = []

    def fake_judge(report, judge_model, generation_model):
        judged.append((judge_model, generation_model))
        return CriticOutput(overall_score=2, critical_gaps=["Break-even differs between sections."],
                            final_verdict="Not ready.", most_important_fix="Reconcile the figures.")

    monkeypatch.setattr(harness, "run_judge", fake_judge)
    path = ev.save_judgements(tmp_path, "claude-sonnet-5-5")

    assert judged == [("claude-sonnet-5-5", "claude-haiku-5-5")]
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert path.name == "judge-claude-sonnet-5-5.json" and list(saved["verdicts"]) == ["Market entry"]
    assert saved["verdicts"]["Market entry"]["critical_gaps"] == ["Break-even differs between sections."]
    assert ev.summary_rows(tmp_path)[1]["judge"] == 2
