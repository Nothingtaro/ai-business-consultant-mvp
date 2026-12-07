#!/usr/bin/env python
"""M4: run the deterministic regression checks over the golden cases, with an
optional LLM-judge pass on a different model.

Default mode replays recorded demo runs (`examples/runs/`) and costs nothing:

    python scripts/run_eval_harness.py

Add `--live` to run the pipeline for real instead of replaying (spends money,
same as `scripts/record_demo_runs.py`):

    python scripts/run_eval_harness.py --live --model claude-sonnet-5

Add `--judge MODEL` to also score each report with an independent LLM judge on
a DIFFERENT model than the one that generated it (spends money - one extra
call per case). Grading with a different model reduces, but does not remove,
self-evaluation bias: the in-pipeline critic agent shares a model family and
training data with the agents it grades; an external judge on a different
model is one step further removed, not a fully independent reviewer.

    python scripts/run_eval_harness.py --judge claude-opus-5

Results are written to `eval_outputs/eval_harness_<timestamp>.json` and a
pass/fail summary is printed. Neither flag runs unless explicitly passed - the
default invocation above never touches the API.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.config import AppConfig  # noqa: E402
from core.demo_runs import load_demo_runs  # noqa: E402
from core.eval_harness import regression_check, summarize_regression_results  # noqa: E402
from core.numeric_audit import audit_prose_numbers  # noqa: E402
from core.schemas import BusinessProblemInput, CriticOutput, EconomicsInput, FinalConsultingReport  # noqa: E402
from core.workflow import run_consulting_workflow  # noqa: E402
from utils.llm_client import build_client, call_agent  # noqa: E402
from utils.markdown_exporter import build_markdown_report  # noqa: E402
from utils.prompt_loader import load_prompt_template  # noqa: E402


SAMPLE_CASES_PATH = Path("examples/sample_cases.json")
EVAL_OUTPUT_DIR = Path("eval_outputs")


def load_cases(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as file:
        cases = json.load(file)
    return [case for case in cases if isinstance(case, dict) and case.get("name")]


def to_input(case: dict) -> BusinessProblemInput:
    return BusinessProblemInput(
        problem=case.get("business_problem") or case.get("problem", ""),
        budget=case.get("budget", "Not specified"),
        geography=case.get("geography", "Not specified"),
        target_customers=case.get("target_customers", "Not specified"),
        constraints=case.get("constraints", "Not specified"),
        expected_output=case.get("expected_output", "Not specified"),
        economics=EconomicsInput(**case["economics"]) if case.get("economics") else None,
    )


def run_judge(report: FinalConsultingReport, judge_model: str, generation_model: str) -> CriticOutput:
    """One live call to `judge_model`, scoring `report` independently of
    whatever model produced it. See prompts/eval_judge.md."""
    config = AppConfig.from_env().with_model(judge_model)
    if not config.has_api_key:
        raise SystemExit(config.missing_api_key_message)
    system_prompt = load_prompt_template(config.prompts_dir, "eval_judge")
    report_markdown = build_markdown_report(report)
    client = build_client(config)
    judge_output, _usage = call_agent(
        system_prompt,
        [report_markdown],
        f"The report above was produced by `{generation_model}`. Score it now.",
        CriticOutput,
        config=config,
        client=client,
    )
    return judge_output


def get_reports(args: argparse.Namespace, cases: list[dict]) -> dict[str, FinalConsultingReport]:
    if not args.live:
        demo_runs = {run.name: run.report for run in load_demo_runs()}
        missing = [case["name"] for case in cases if case["name"] not in demo_runs]
        if missing:
            print(
                f"No recorded demo run for: {', '.join(missing)}. Run "
                "`python scripts/record_demo_runs.py --all` first, or pass --live.",
                file=sys.stderr,
            )
        return {name: report for name, report in demo_runs.items() if name in {case["name"] for case in cases}}

    config = AppConfig.from_env()
    if args.model:
        config = config.with_model(args.model)
    if not config.has_api_key:
        raise SystemExit(config.missing_api_key_message)

    reports = {}
    for case in cases:
        print(f"Running live: {case['name']}")
        reports[case["name"]] = run_consulting_workflow(input_data=to_input(case), config=config)
    return reports


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true", help="Run the pipeline for real instead of replaying demo runs. Spends money.")
    parser.add_argument("--model", default=None, help="Model to use with --live. Defaults to the configured model.")
    parser.add_argument("--judge", default=None, metavar="MODEL", help="Also score each report with this model. Spends money.")
    parser.add_argument("--case", action="append", default=[], help="Case name to evaluate (repeatable). Defaults to all.")
    args = parser.parse_args()

    cases = load_cases(SAMPLE_CASES_PATH)
    if args.case:
        cases = [case for case in cases if case["name"] in args.case]
    if not cases:
        parser.error("No cases selected.")

    reports = get_reports(args, cases)
    if not reports:
        print("No reports available to evaluate.", file=sys.stderr)
        return 1

    regression_results = {name: regression_check(report) for name, report in reports.items()}
    print(summarize_regression_results(regression_results))

    # Informational only - a coarse hint for human review, not part of the
    # pass/fail verdict. See core/numeric_audit.py for why.
    numeric_audit_results = {name: audit_prose_numbers(report) for name, report in reports.items()}
    if any(numeric_audit_results.values()):
        print("\nNumeric audit hints (informational - verify by hand, not proof of an error):")
        for name, findings in numeric_audit_results.items():
            for field_name, values in findings.items():
                print(f"  {name} / {field_name}: {values}")

    judge_results: dict[str, dict] = {}
    if args.judge:
        generation_model = args.model or AppConfig.from_env().model
        for name, report in reports.items():
            print(f"\nJudging with {args.judge}: {name}")
            judge_output = run_judge(report, args.judge, generation_model)
            judge_results[name] = judge_output.model_dump()
            print(f"  overall_score={judge_output.overall_score}  {judge_output.final_verdict}")

    EVAL_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    out_path = EVAL_OUTPUT_DIR / f"eval_harness_{timestamp}.json"
    out_path.write_text(
        json.dumps(
            {
                "timestamp": timestamp,
                "mode": "live" if args.live else "replay",
                "regression_results": regression_results,
                "numeric_audit_results": numeric_audit_results,
                "judge_results": judge_results,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\nSaved: {out_path}")

    any_regression_failures = any(violations for violations in regression_results.values())
    return 1 if any_regression_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
