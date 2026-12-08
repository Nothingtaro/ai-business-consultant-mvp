#!/usr/bin/env python
"""Record v1 fixed-chain runs of the sample cases.

This spends money: it runs the twelve-agent v1 chain for real, once per case.
Set a spend alert in the Anthropic Console before running it. Pass `--out`:
the default, `examples/runs/`, holds the recorded v2 examples the workspace
replays, and the eval harness reads its cases from there.

    python scripts/record_demo_runs.py --list
    python scripts/record_demo_runs.py --case "Retail Expansion"
    python scripts/record_demo_runs.py --all --model claude-sonnet-5

The recorded numbers are the run's own: tokens, cache reads, latency and cost per
agent, exactly as the API reported them. Nothing is synthesized: a recorded run
is what the pipeline did.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.config import AppConfig  # noqa: E402
from core.demo_runs import DEMO_RUNS_DIR, save_demo_run  # noqa: E402
from core.schemas import BusinessProblemInput, EconomicsInput  # noqa: E402
from core.workflow import WORKFLOW_STEPS, run_consulting_workflow  # noqa: E402


SAMPLE_CASES_PATH = Path("examples/sample_cases.json")


def load_cases(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as file:
        cases = json.load(file)
    return [case for case in cases if isinstance(case, dict) and case.get("name")]


def to_input(case: dict) -> BusinessProblemInput:
    # Every sample case in examples/sample_cases.json carries an `economics`
    # block - dropping it here meant every recorded demo ran the financial and
    # capacity engines in their weakest, all-assumption mode, and never
    # demonstrated the management_provided locking path at all.
    # See AUDIT_FINDINGS.md finding H2.
    return BusinessProblemInput(
        problem=case.get("business_problem") or case.get("problem", ""),
        budget=case.get("budget", "Not specified"),
        geography=case.get("geography", "Not specified"),
        target_customers=case.get("target_customers", "Not specified"),
        constraints=case.get("constraints", "Not specified"),
        expected_output=case.get("expected_output", "Not specified"),
        economics=EconomicsInput(**case["economics"]) if case.get("economics") else None,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--case", action="append", default=[], help="Case name to record (repeatable).")
    parser.add_argument("--all", action="store_true", help="Record every sample case.")
    parser.add_argument("--list", action="store_true", help="List the available case names and exit.")
    parser.add_argument("--model", default=None, help="Override the configured model for this recording.")
    parser.add_argument("--out", type=Path, default=DEMO_RUNS_DIR, help="Output directory.")
    args = parser.parse_args()

    cases = load_cases(SAMPLE_CASES_PATH)
    if args.list:
        for case in cases:
            print(case["name"])
        return 0

    selected = cases if args.all else [case for case in cases if case["name"] in args.case]
    if not selected:
        parser.error("Nothing selected. Pass --all, or --case with a name from --list.")

    config = AppConfig.from_env()
    if args.model:
        config = config.with_model(args.model)
    if not config.has_api_key:
        print(config.missing_api_key_message, file=sys.stderr)
        return 1

    print(f"Recording {len(selected)} case(s) on {config.model}. This calls the API for real.\n")
    failures: list[str] = []
    for case in selected:
        print(f"  {case['name']}", flush=True)
        total_steps = len(WORKFLOW_STEPS)
        try:
            report = run_consulting_workflow(
                input_data=to_input(case),
                config=config,
                resume=False,
                progress_callback=lambda index, step, _output: print(
                    f"    {index:>2}/{total_steps}  {step.title}", flush=True
                ),
            )
        except Exception as exc:  # one failed case must not cost the rest of the batch
            failures.append(case["name"])
            print(f"    FAILED: {type(exc).__name__}: {exc}\n", flush=True)
            continue
        path = save_demo_run(case["name"], report, directory=args.out)
        usage = report.usage
        print(
            f"    -> {path}  "
            f"{usage.total_input_tokens:,} in / {usage.output_tokens:,} out  "
            f"cache {usage.cache_hit_rate:.0%}  "
            f"${usage.cost_usd:.4f}  "
            f"{usage.latency_seconds:.1f}s\n",
            flush=True,
        )
    if failures:
        print(f"{len(failures)} case(s) failed: {', '.join(failures)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
