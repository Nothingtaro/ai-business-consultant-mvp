#!/usr/bin/env python
"""Measure the routed workspace (README: Results), and compare it with the v1
fixed chain or with another version of itself.

Each step spends money only where marked:

    # 1. Routing accuracy: one router call per case (cheap), plan computed offline.
    python scripts/run_v2_eval.py routing --model claude-haiku-5-5 --out <dir>/routing_results.json

    # 2. Run cases end to end with v2 (spends money; runs cases in parallel).
    #    The prompts are copied into <dir>/prompts, the version the runs were made with.
    python scripts/run_v2_eval.py run --set samples --out examples/eval_baselines/v2-2026-12-haiku-5-5
    python scripts/run_v2_eval.py run --set routing --out examples/eval_baselines/v2-2026-12-routing-cases-haiku-5-5

    # 3a. Results of one version (offline, unless --judge is given): cost and time
    #     by request type, every run, the saved judge scores and routing accuracy.
    python scripts/run_v2_eval.py summary <dir> [<dir> ...] [--routing-results <file>] [--judge MODEL]

    # 3b. v1 against v2 (offline, unless --judge is given).
    python scripts/run_v2_eval.py compare --v1 examples/eval_baselines/v1-fixed-chain-haiku-5-5 \
        --v2 examples/eval_baselines/v2-routed-haiku-5-5 --routing-runs examples/eval_baselines/v2-routing-cases-haiku-5-5 \
        [--judge claude-haiku-5-5] --out docs/evaluation-results.md

    # 4. Word budgets (offline): words the memo and deck can print, and fields over budget.
    python scripts/run_v2_eval.py budget --a <before> --b <after>

    # 5. Pairwise judge (spends money, unless --estimate is given): which of two
    #    versions of the same document is better, each pair asked in both orders.
    python scripts/run_v2_eval.py pairwise --part revision --a <runs> --judge claude-sonnet-5-5 --out <file>
    python scripts/run_v2_eval.py pairwise --part deck --a <before> --b <after> --judge claude-sonnet-5-5 --out <file>

`run --mode full` skips the router and runs every agent including the deck,
the same plan for every case, so two code versions can be compared without
routing noise. Each run directory holds `runs/<slug>.run.json` (the demo-run
format) and `metrics/<slug>.json` (wall time, plan, status) written by step 2.
"""

from __future__ import annotations

import argparse
import json
import shutil
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pandas as pd  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

from core.config import AppConfig, model_option  # noqa: E402
from core.demo_runs import load_demo_runs, save_demo_run, slugify  # noqa: E402
from core.eval_harness import regression_check  # noqa: E402
from core.numeric_audit import audit_prose_numbers  # noqa: E402
from core.orchestrator import USER_MODES, plan_execution, run_orchestrated  # noqa: E402
from core.router import route_request  # noqa: E402
from core.schemas import BusinessProblemInput, EconomicsInput, FinalConsultingReport  # noqa: E402
from core.text_budget import overruns, printed_words  # noqa: E402
from tools.data_profiler import build_data_profile  # noqa: E402
from utils.deck_pdf_exporter import MBB_MEDIAN_WORDS, VISUAL_SHARE, deck_text, measure_deck  # noqa: E402
from utils.json_parser import model_to_markdown  # noqa: E402
from utils.llm_client import call_agent, estimate_tokens  # noqa: E402
from utils.prompt_loader import load_prompt_template  # noqa: E402

ROUTING_CASES = Path("examples/eval_cases/routing_cases.json")
SAMPLE_CASES = Path("examples/sample_cases.json")
DATA_DIR = Path("examples/eval_cases/data")


def load_set(name: str) -> list[dict]:
    if name == "routing":
        return json.loads(ROUTING_CASES.read_text(encoding="utf-8"))
    cases = json.loads(SAMPLE_CASES.read_text(encoding="utf-8"))
    return [
        {**case, "problem": case.get("business_problem") or case.get("problem", ""),
         "expected_intent": "complex_problem", "acceptable": ["complex_problem", "problem_solving"],
         "must_include": [], "must_exclude": []}
        for case in cases if case.get("name")
    ]


def to_input(case: dict) -> BusinessProblemInput:
    return BusinessProblemInput(
        problem=case["problem"],
        budget=case.get("budget") or "Not specified",
        geography=case.get("geography") or "Not specified",
        target_customers=case.get("target_customers") or "Not specified",
        constraints=case.get("constraints") or "Not specified",
        expected_output=case.get("expected_output") or "Not specified",
        economics=EconomicsInput(**case["economics"]) if case.get("economics") else None,
    )


def load_data(case: dict):
    if not case.get("dataset"):
        return None, None
    path = DATA_DIR / case["dataset"]
    frame = pd.read_csv(path)
    return frame, build_data_profile(frame, path.name)


def config_for(model: str) -> AppConfig:
    config = AppConfig.from_env().with_model(model)
    if not config.has_api_key:
        raise SystemExit(config.missing_api_key_message)
    return config


# --- 1. routing ---------------------------------------------------------------


def cmd_routing(args) -> int:
    config = config_for(args.model)
    cases = load_set("routing") + load_set("samples")
    rows = []

    def one(case):
        frame, profile = load_data(case)
        decision, usage = route_request(to_input(case), config, data_profile=profile)
        plan = plan_execution(decision, has_data=frame is not None)
        return case, decision, plan, usage

    with ThreadPoolExecutor(max_workers=4) as pool:
        for case, decision, plan, usage in pool.map(one, cases):
            steps = set(plan.steps)
            rows.append({
                "name": case["name"], "expected": case["expected_intent"], "got": decision.intent,
                "confidence": decision.confidence, "mode": plan.mode, "steps": plan.steps,
                "exact": decision.intent == case["expected_intent"],
                "acceptable": decision.intent in case["acceptable"],
                "under": [k for k in case["must_include"] if k not in steps],
                "over": [k for k in case["must_exclude"] if k in steps],
                "cost_usd": usage.cost_usd, "latency_s": usage.latency_seconds,
            })
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    exact = sum(r["exact"] for r in rows)
    ok = sum(r["acceptable"] for r in rows)
    print(f"Routing: exact {exact}/{len(rows)}, acceptable {ok}/{len(rows)}, "
          f"under-trigger {sum(bool(r['under']) for r in rows)}, over-trigger {sum(bool(r['over']) for r in rows)}")
    for r in rows:
        flag = "OK " if r["acceptable"] and not r["under"] and not r["over"] else "MISS"
        print(f"  {flag} {r['name'][:38]:38s} expected={r['expected']:17s} got={r['got']:17s} mode={r['mode']:9s} "
              f"under={r['under'] or '-'} over={r['over'] or '-'}")
    print(f"Saved {out}")
    return 0


# --- 2. run --------------------------------------------------------------------------


def cmd_run(args) -> int:
    config = config_for(args.model)
    cases = load_set(args.set)
    if args.case:
        cases = [c for c in cases if c["name"] in args.case]
    out = Path(args.out)
    (out / "runs").mkdir(parents=True, exist_ok=True)
    (out / "metrics").mkdir(parents=True, exist_ok=True)
    # The prompts these runs are made with, so a later run can be compared
    # knowing what changed in between.
    shutil.copytree(config.prompts_dir, out / "prompts", dirs_exist_ok=True)

    def one(case):
        frame, profile = load_data(case)
        started = time.perf_counter()
        try:
            report = run_orchestrated(to_input(case), config, data_profile=profile, dataframe=frame, resume=False,
                                      mode=args.mode)
        except Exception as exc:  # recorded, not raised: one failure must not stop the batch
            metrics = {"name": case["name"], "status": "failed", "error": f"{type(exc).__name__}: {exc}"[:500],
                       "wall_seconds": time.perf_counter() - started}
        else:
            save_demo_run(case["name"], report, directory=out / "runs")
            plan = report.execution_plan
            metrics = {"name": case["name"], "status": "done", "wall_seconds": time.perf_counter() - started,
                       "mode": plan.mode if plan else None, "steps": plan.steps if plan else None,
                       "intent": plan.decision.intent if plan and plan.decision else None}
        (out / "metrics" / f"{slugify(case['name'])}.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
        print(f"  {metrics['status']:6s} {case['name']}  {metrics['wall_seconds']:.0f}s", flush=True)
        return metrics

    print(f"Running {len(cases)} case(s) with v2 on {config.model} in {args.mode} mode, {args.workers} at a time. "
          "This calls the API.")
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(one, cases))
    failed = [m["name"] for m in results if m["status"] != "done"]
    print(f"Done: {len(results) - len(failed)} succeeded, {len(failed)} failed {failed or ''}")
    return 1 if failed else 0


# --- 3a. summary ---------------------------------------------------------------------------
#
# The results of one version, read from its run directories: what each kind of
# request cost and took, every run, the judge's saved scores, and routing
# accuracy. Offline, so the published tables can be rebuilt without a key.
# `--judge` first scores every report that has a memo (a chat reply or a single
# answer is not a consulting report) and saves the verdicts beside the runs.

INTENT_ORDER = ["conversation", "general_question", "data_analysis", "report_design", "problem_solving",
                "complex_problem"]


def _judgements(directory: Path) -> dict[str, dict]:
    """Saved verdicts by case name, from the directory's judge-<model>.json files."""
    verdicts: dict[str, dict] = {}
    for path in sorted(directory.glob("judge-*.json")):
        saved = json.loads(path.read_text(encoding="utf-8"))
        for name, verdict in saved.get("verdicts", {}).items():
            verdicts[name] = {**verdict, "judge_model": saved.get("model")}
    return verdicts


def save_judgements(directory: Path, model: str) -> Path:
    """Score every report with a memo in `directory` (spends money) and save
    the verdicts as judge-<model>.json."""
    from scripts.run_eval_harness import run_judge

    verdicts = {}
    for name, report in sorted(_reports(directory).items()):
        if report.executive_memo is None:
            continue
        generation_model = report.usage.steps[0].model if report.usage.steps else "unknown"
        verdicts[name] = run_judge(report, model, generation_model).model_dump()
        print(f"  judged {name}: {verdicts[name]['overall_score']}", flush=True)
    path = directory / f"judge-{model}.json"
    path.write_text(json.dumps({"model": model, "verdicts": verdicts}, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def summary_rows(directory: Path) -> list[dict]:
    reports, metrics, judged = _reports(directory), _metrics(directory), _judgements(directory)
    rows = []
    for name, m in sorted(metrics.items()):
        row = {"name": name, "status": m["status"], "intent": m.get("intent"), "mode": m.get("mode"),
               "agents": len(m.get("steps") or []), "wall": m.get("wall_seconds"),
               "judge": (judged.get(name) or {}).get("overall_score")}
        report = reports.get(name)
        if report is not None:
            row.update(_row(report, m.get("wall_seconds")))
        rows.append(row)
    return rows


def _spread(values: list[float], fmt: str) -> str:
    """The mean, with the range when the values differ."""
    mean, low, high = fmt.format(statistics.mean(values)), fmt.format(min(values)), fmt.format(max(values))
    return mean if low == high else f"{mean} ({low}–{high})"


def routing_markdown(results: list[dict]) -> list[str]:
    n = len(results)
    lines = ["## Routing accuracy", "",
             f"- Exact intent: {sum(r['exact'] for r in results)} of {n}",
             f"- Acceptable intent: {sum(r['acceptable'] for r in results)} of {n}",
             f"- Under-triggered (a required agent missing): {sum(bool(r['under']) for r in results)}",
             f"- Over-triggered (an excluded agent ran): {sum(bool(r['over']) for r in results)}",
             "", "| Case | Expected | Got | Plan | Missing | Extra |", "|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['name']} | {r['expected']} | {r['got'] or '—'} | {r['mode'] or '—'} | "
                     f"{', '.join(r['under']) or '—'} | {', '.join(r['over']) or '—'} |")
    return lines


def summary_markdown(directories: list[Path], routing: list[dict] | None = None) -> str:
    rows = [row for directory in directories for row in summary_rows(directory)]
    done = [r for r in rows if r["status"] == "done"]
    order = {intent: i for i, intent in enumerate(INTENT_ORDER)}
    groups: dict[tuple, list[dict]] = {}
    for r in done:
        groups.setdefault((r["intent"], r["mode"]), []).append(r)

    lines = ["## By request type", "", "| Intent | Plan | Runs | Agents | Cost per run | Time per run |",
             "|---|---|---:|---:|---:|---:|"]
    for (intent, mode), group in sorted(groups.items(), key=lambda kv: (order.get(kv[0][0], 99), str(kv[0][1]))):
        lines.append(f"| {intent} | {mode} | {len(group)} | {_spread([r['agents'] for r in group], '{:.0f}')} | "
                     f"{_spread([r['cost'] for r in group], '${:.4f}')} | "
                     f"{_spread([r['wall'] for r in group], '{:.0f} s')} |")
    failed = [r["name"] for r in rows if r["status"] != "done"]
    lines += ["", f"{len(done)} of {len(rows)} runs completed." + (f" Failed: {', '.join(failed)}." if failed else ""),
              "", "## Runs", "", "| Case | Intent | Plan | Agents | Calls | Cost | Time | Judge |",
              "|---|---|---|---:|---:|---:|---:|---:|"]
    for r in sorted(rows, key=lambda r: (order.get(r["intent"], 99), r["name"])):
        if r["status"] != "done":
            lines.append(f"| {r['name']} | {r['intent'] or '—'} | failed | | | | | |")
            continue
        judge = r["judge"] if r["judge"] is not None else "—"
        lines.append(f"| {r['name']} | {r['intent']} | {r['mode']} | {r['agents']} | {r['calls']} | "
                     f"${r['cost']:.4f} | {r['wall']:.0f} s | {judge} |")
    scores = [r["judge"] for r in done if r["judge"] is not None]
    if scores:
        lines += ["", f"Judge: mean {statistics.mean(scores):.2f} over {len(scores)} reports, on a 1-5 scale where 5 "
                      "means executive-ready without further work."]
    if routing:
        lines += ["", *routing_markdown(routing)]
    return "\n".join(lines) + "\n"


def cmd_summary(args) -> int:
    directories = [Path(d) for d in args.runs]
    if args.judge:
        print(f"Judging every report with a memo on {args.judge}. This calls the API.")
        for directory in directories:
            print(f"Saved {save_judgements(directory, args.judge)}")
    routing = json.loads(Path(args.routing_results).read_text(encoding="utf-8")) if args.routing_results else None
    text = summary_markdown(directories, routing)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"Saved {args.out}")
    else:
        print(text)
    return 0


# --- 3b. compare ---------------------------------------------------------------------------


def _reports(directory: Path) -> dict[str, FinalConsultingReport]:
    runs_dir = directory / "runs" if (directory / "runs").exists() else directory
    return {run.name: run.report for run in load_demo_runs(runs_dir)}


def _metrics(directory: Path) -> dict[str, dict]:
    folder = directory / "metrics"
    if not folder.exists():
        return {}
    return {m["name"]: m for m in (json.loads(p.read_text(encoding="utf-8")) for p in folder.glob("*.json"))}


def _row(report: FinalConsultingReport, wall: float | None) -> dict:
    usage = report.usage
    return {
        "calls": len(usage.steps),
        "in": usage.total_input_tokens,
        "out": usage.output_tokens,
        "cost": usage.cost_usd,
        "wall": wall if wall is not None else usage.latency_seconds,
        "violations": len(regression_check(report)),
        "numeric_hints": sum(len(v) for v in audit_prose_numbers(report).values()),
    }


def _judge(report: FinalConsultingReport, model: str) -> int | None:
    from scripts.run_eval_harness import run_judge

    try:
        return run_judge(report, model, report.usage.steps[0].model if report.usage.steps else "unknown").overall_score
    except Exception as exc:  # noqa: BLE001 - a judge failure is a missing score, not a failed comparison
        print(f"  judge failed: {type(exc).__name__}", file=sys.stderr)
        return None


def cmd_compare(args) -> int:
    v1_dir, v2_dir = Path(args.v1), Path(args.v2)
    v1 = _reports(v1_dir)
    v2 = _reports(v2_dir)
    v2_metrics = _metrics(v2_dir)
    names = [c["name"] for c in load_set("samples")]

    lines = ["# v1 fixed chain vs v2 dynamic orchestration", "",
             f"Model: both on the same model. v1 = `{v1_dir}`, v2 = `{v2_dir}`.", "",
             "## Complex cases (the six sample cases)", "",
             "| Case | v1 status | v2 status | v2 mode | Calls v1 / v2 | Cost v1 / v2 | Wall time v1 / v2 | Regression violations v1 / v2 |"
             + (" Judge v1 / v2 |" if args.judge else ""),
             "|---|---|---|---|---|---|---|---|" + ("---|" if args.judge else "")]
    agg = {"v1": [], "v2": []}
    judge_scores = {"v1": [], "v2": []}
    for name in names:
        r1, r2 = v1.get(name), v2.get(name)
        m2 = v2_metrics.get(name, {})
        a = _row(r1, None) if r1 else None
        b = _row(r2, m2.get("wall_seconds")) if r2 else None
        if a:
            agg["v1"].append(a)
        if b:
            agg["v2"].append(b)
        j1 = _judge(r1, args.judge) if (args.judge and r1) else None
        j2 = _judge(r2, args.judge) if (args.judge and r2) else None
        if j1 is not None:
            judge_scores["v1"].append(j1)
        if j2 is not None:
            judge_scores["v2"].append(j2)
        fmt = lambda x, k, f: f.format(x[k]) if x else "—"  # noqa: E731
        lines.append(
            f"| {name} | {'done' if r1 else 'failed'} | {'done' if r2 else m2.get('status', 'missing')} | "
            f"{r2.execution_plan.mode if r2 and r2.execution_plan else '—'} | "
            f"{fmt(a, 'calls', '{}')} / {fmt(b, 'calls', '{}')} | {fmt(a, 'cost', '${:.3f}')} / {fmt(b, 'cost', '${:.3f}')} | "
            f"{fmt(a, 'wall', '{:.0f}s')} / {fmt(b, 'wall', '{:.0f}s')} | {fmt(a, 'violations', '{}')} / {fmt(b, 'violations', '{}')} |"
            + (f" {j1 if j1 is not None else '—'} / {j2 if j2 is not None else '—'} |" if args.judge else "")
        )

    def mean(rows, key):
        return statistics.mean(r[key] for r in rows) if rows else float("nan")

    lines += ["", "| Average over completed runs | v1 | v2 | Change |", "|---|---:|---:|---:|"]
    for key, label, f in (("calls", "Model calls", "{:.1f}"), ("cost", "Cost (USD)", "{:.4f}"), ("wall", "Wall time (s)", "{:.0f}"),
                          ("in", "Input tokens", "{:,.0f}"), ("violations", "Regression violations", "{:.2f}")):
        a, b = mean(agg["v1"], key), mean(agg["v2"], key)
        change = f"{(b - a) / a * 100:+.0f}%" if a else "—"
        lines.append(f"| {label} | {f.format(a)} | {f.format(b)} | {change} |")
    lines.append(f"| Success rate | {len(agg['v1'])}/{len(names)} | {len(agg['v2'])}/{len(names)} | |")
    if args.judge and judge_scores["v1"] and judge_scores["v2"]:
        lines.append(f"| Judge score (1-5, `{args.judge}`) | {statistics.mean(judge_scores['v1']):.2f} | {statistics.mean(judge_scores['v2']):.2f} | |")

    if args.routing_runs:
        rr_dir = Path(args.routing_runs)
        rr = _reports(rr_dir)
        rr_metrics = _metrics(rr_dir)
        v1_cost = mean(agg["v1"], "cost")
        v1_wall = mean(agg["v1"], "wall")
        lines += ["", "## Requests that do not need a full engagement", "",
                  f"v1 has no router: every request runs the same chain. v1 figures below are the measured v1 average "
                  f"from the complex cases (${v1_cost:.3f}, {v1_wall:.0f}s), an estimate for these requests.", "",
                  "| Request | Intent | Mode | Agents | Cost v2 | Wall v2 | Cost vs v1 | Time vs v1 |", "|---|---|---|---|---:|---:|---:|---:|"]
        for case in load_set("routing"):
            report = rr.get(case["name"])
            m = rr_metrics.get(case["name"], {})
            if report is None:
                lines.append(f"| {case['name']} | — | {m.get('status', 'missing')} | — | — | — | — | — |")
                continue
            plan = report.execution_plan
            cost = report.usage.cost_usd
            wall = m.get("wall_seconds", report.usage.latency_seconds)
            lines.append(
                f"| {case['name']} | {plan.decision.intent if plan and plan.decision else '—'} | {plan.mode if plan else '—'} | "
                f"{len(plan.steps) if plan else '—'} | ${cost:.4f} | {wall:.0f}s | {cost / v1_cost * 100:.0f}% | {wall / v1_wall * 100:.0f}% |"
            )

    if args.routing_results and Path(args.routing_results).exists():
        rows = json.loads(Path(args.routing_results).read_text(encoding="utf-8"))
        lines += ["", "## Routing accuracy", "",
                  f"- Exact intent: {sum(r['exact'] for r in rows)}/{len(rows)}",
                  f"- Acceptable intent: {sum(r['acceptable'] for r in rows)}/{len(rows)}",
                  f"- Under-triggered (a required agent missing): {sum(bool(r['under']) for r in rows)}",
                  f"- Over-triggered (an excluded agent ran): {sum(bool(r['over']) for r in rows)}", "",
                  "| Case | Expected | Got | Mode | Missing | Extra |", "|---|---|---|---|---|---|"]
        for r in rows:
            lines.append(f"| {r['name']} | {r['expected']} | {r['got']} | {r['mode']} | {', '.join(r['under']) or '—'} | {', '.join(r['over']) or '—'} |")

    Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\nSaved {args.out}")
    return 0


# --- 4. pairwise ---------------------------------------------------------------------------
#
# The absolute 1-5 judge scored almost every report 2, so it cannot see a change
# either way. A pairwise judge answers a narrower question, which of two
# versions of the same document is better, and asks it twice with the order
# swapped: a pair counts as won only when both orders agree, which cancels the
# judge's position bias. Defined here, not in core/schemas.py, because it is
# an evaluation contract, not an agent's.


class PairwiseVerdict(BaseModel):
    better: Literal["first", "second", "tie"]
    reasons: list[str] = Field(default_factory=list)


# Judge output is short; thinking is billed as output and not visible, so the
# estimate assumes a budget for it. Stated in the estimate's output.
_ESTIMATED_JUDGE_OUTPUT_TOKENS = 2_500
_JUDGE_INSTRUCTIONS = "Compare Document 1 and Document 2 for the decision in the brief now."
# The deck is judged as the client sees it, page by page, and the judge is told
# its role: told nothing, a judge rewards the deck that reads like a
# memo, which is the deck the reader found too heavy.
_DECK_INSTRUCTIONS = (
    "Both documents are slide decks, shown as text page by page: each page is its title and one exhibit (a chart, "
    "a table or a diagram, described in words), and the appendix is listed by page title. Each deck is the visual "
    "companion to a decision memo that carries the reasoning in prose. Judge which deck lets a senior executive, "
    "flipping through it before the meeting, see the answer, the evidence that proves each page's title, and the "
    "decision asked. A deck does not get better by carrying more sentences. " + _JUDGE_INSTRUCTIONS)
_PARTS = {
    "revision": ("memo before the critic's revision", "memo after it"),
    "memo": ("memo in --a", "memo in --b"),
    "deck": ("deck in --a", "deck in --b"),
}


def _part_text(report: FinalConsultingReport, attribute: str) -> str | None:
    value = getattr(report, attribute)
    if attribute == "deck_outline":  # the deck as rendered, not the storyline it is drawn from
        return deck_text(report) if value is not None and report.conversation_reply is None else None
    return model_to_markdown(value) if value is not None else None


def pairwise_pairs(part: str, a_dir: Path, b_dir: Path | None) -> list[tuple[str, str, str, str]]:
    """(case name, brief, document A, document B) for every case that has both.
    `revision` compares the memo the critic reviewed (A) with the revised memo
    (B) inside the same runs; `memo` and `deck` compare the same case across
    two run directories."""
    a_reports = _reports(a_dir)
    b_reports = _reports(b_dir) if b_dir else {}
    pairs = []
    for name, report in a_reports.items():
        if part == "revision":
            first, second = _part_text(report, "memo_before_revision"), _part_text(report, "executive_memo")
        else:
            other = b_reports.get(name)
            attribute = "executive_memo" if part == "memo" else "deck_outline"
            first = _part_text(report, attribute)
            second = _part_text(other, attribute) if other else None
        if first and second:
            pairs.append((name, report.business_input.to_markdown().strip(), first, second))
    return pairs


def judge_pair(config: AppConfig, system_prompt: str, brief: str, a: str, b: str,
               instructions: str = _JUDGE_INSTRUCTIONS) -> dict:
    """Ask twice, A first and then B first. The outcome is A or B only when
    both orders agree; any disagreement, or a tie in either, is a tie."""
    first_order, usage_1 = call_agent(system_prompt, [brief, f"# Document 1\n\n{a}", f"# Document 2\n\n{b}"],
                                      instructions, PairwiseVerdict, config=config)
    second_order, usage_2 = call_agent(system_prompt, [brief, f"# Document 1\n\n{b}", f"# Document 2\n\n{a}"],
                                       instructions, PairwiseVerdict, config=config)
    said_1 = {"first": "A", "second": "B", "tie": "tie"}[first_order.better]
    said_2 = {"first": "B", "second": "A", "tie": "tie"}[second_order.better]
    return {
        "outcome": said_1 if said_1 == said_2 else "tie",
        "orders": [said_1, said_2],
        "reasons": [first_order.reasons, second_order.reasons],
        "cost_usd": usage_1.cost_usd + usage_2.cost_usd,
    }


def estimate_pairwise_cost(model: str, system_prompt: str, pairs: list[tuple[str, str, str, str]],
                           instructions: str = _JUDGE_INSTRUCTIONS) -> dict:
    """Offline: input tokens from the documents' text (4 characters a token),
    output from `_ESTIMATED_JUDGE_OUTPUT_TOKENS`, two calls a pair."""
    option = model_option(model)
    if option is None:
        raise SystemExit(f"Unknown model {model!r}.")
    calls = 0
    cost = 0.0
    input_tokens = 0
    for _name, brief, a, b in pairs:
        tokens = estimate_tokens("\n\n".join((system_prompt, brief, a, b, instructions))) + 300  # + schema
        input_rate, output_rate = option.rates(prompt_tokens=tokens)
        calls += 2
        input_tokens += 2 * tokens
        cost += 2 * (tokens * input_rate + _ESTIMATED_JUDGE_OUTPUT_TOKENS * output_rate) / 1_000_000
    return {"pairs": len(pairs), "calls": calls, "input_tokens": input_tokens, "cost_usd": cost}


def cmd_pairwise(args) -> int:
    if args.part != "revision" and not args.b:
        raise SystemExit(f"--part {args.part} compares two run directories: give --b too.")
    pairs = pairwise_pairs(args.part, Path(args.a), Path(args.b) if args.b else None)
    if not pairs:
        raise SystemExit("No case has both documents to compare.")
    system_prompt = load_prompt_template(Path("prompts"), "eval_pairwise")
    instructions = _DECK_INSTRUCTIONS if args.part == "deck" else _JUDGE_INSTRUCTIONS
    estimate = estimate_pairwise_cost(args.judge, system_prompt, pairs, instructions)
    print(f"{estimate['pairs']} pair(s), {estimate['calls']} judge calls on {args.judge}: about "
          f"{estimate['input_tokens']:,} input tokens and ${estimate['cost_usd']:.3f}, assuming "
          f"{_ESTIMATED_JUDGE_OUTPUT_TOKENS:,} output tokens (thinking included) per call.")
    if args.estimate:
        return 0

    config = config_for(args.judge)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        verdicts = list(pool.map(lambda pair: judge_pair(config, system_prompt, pair[1], pair[2], pair[3], instructions),
                                 pairs))

    a_label, b_label = _PARTS[args.part]
    count = {key: sum(v["outcome"] == key for v in verdicts) for key in ("A", "B", "tie")}
    split = sum(v["orders"][0] != v["orders"][1] for v in verdicts)
    lines = [f"# Pairwise judge: {args.part}", "",
             f"A = {a_label}, B = {b_label}. Judge `{args.judge}`, each pair asked in both orders; "
             "a pair is won only when both orders agree."
             + (" Decks are judged as rendered, page by page, and the judge is told a deck is the memo's visual "
                "companion." if args.part == "deck" else ""), "",
             "| Case | A first | B first | Outcome |", "|---|---|---|---|"]
    for (name, *_), verdict in zip(pairs, verdicts):
        lines.append(f"| {name} | {verdict['orders'][0]} | {verdict['orders'][1]} | **{verdict['outcome']}** |")
    lines += ["", f"- B better: {count['B']}/{len(pairs)}", f"- A better: {count['A']}/{len(pairs)}",
              f"- Tie: {count['tie']}/{len(pairs)} ({split} of them because the two orders disagreed)",
              f"- Judge cost: ${sum(v['cost_usd'] for v in verdicts):.3f}"]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out.with_suffix(".json").write_text(json.dumps(
        [{"name": name, **verdict} for (name, *_), verdict in zip(pairs, verdicts)], indent=2, ensure_ascii=False,
    ), encoding="utf-8")
    print("\n".join(lines))
    print(f"\nSaved {out} and {out.with_suffix('.json')}")
    return 0


def cmd_budget(args) -> int:
    """Offline: per case, the words the client documents can print and the fields over budget."""
    a = _reports(Path(args.a))
    b = _reports(Path(args.b)) if args.b else {}
    lines = ["| Case | Printed words A | B | Over budget A | B |", "|---|---:|---:|---:|---:|"]
    totals = {"a": [], "b": []}
    for name in sorted(set(a) | set(b)):
        ra, rb = a.get(name), b.get(name)
        cells = []
        for key, report in (("a", ra), ("b", rb)):
            if report is None:
                cells.append(("—", "—"))
                continue
            row = (printed_words(report), len(overruns(report)))
            totals[key].append(row)
            cells.append(row)
        lines.append(f"| {name} | {cells[0][0]} | {cells[1][0]} | {cells[0][1]} | {cells[1][1]} |")
    for key in ("a", "b"):
        if totals[key]:
            words = statistics.mean(r[0] for r in totals[key])
            over = statistics.mean(r[1] for r in totals[key])
            lines.append(f"\nMean {key.upper()}: {words:.0f} printed words, {over:.1f} fields over budget "
                         f"({len(totals[key])} runs)")

    # The deck against strategy-firm reading decks: words per body
    # page and the share of pages that are charts, diagrams or tables of figures.
    lines += ["", f"Deck pages (public strategy-firm decks: median {MBB_MEDIAN_WORDS} words a body page, "
                  f"about 63% visual; target at least {VISUAL_SHARE:.0%} visual)",
              "| Case | Run | Body pages | Median words | Max words | Visual pages | Summary words |",
              "|---|---|---:|---:|---:|---:|---:|"]
    for name in sorted(set(a) | set(b)):
        for key, runs in (("A", a), ("B", b)):
            measure = measure_deck(runs[name]) if name in runs else None
            if measure is not None:
                lines.append(f"| {name} | {key} | {measure.pages} | {measure.median_words:g} | {measure.max_words} | "
                             f"{measure.visual} of {measure.pages} | {measure.summary_words} |")
    print("\n".join(lines))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("routing")
    p.add_argument("--model", default="claude-haiku-5-5")
    p.add_argument("--out", default="eval_outputs/routing_results.json")
    p = sub.add_parser("run")
    p.add_argument("--set", choices=["samples", "routing"], required=True)
    p.add_argument("--model", default="claude-haiku-5-5")
    p.add_argument("--out", required=True)
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--case", action="append", default=[])
    p.add_argument("--mode", choices=USER_MODES, default="auto",
                   help="auto routes each case; full runs every agent and the deck, with no router.")
    p = sub.add_parser("compare")
    p.add_argument("--v1", required=True)
    p.add_argument("--v2", required=True)
    p.add_argument("--routing-runs", default=None)
    p.add_argument("--routing-results", default="eval_outputs/routing_results.json")
    p.add_argument("--judge", default=None)
    p.add_argument("--out", default="docs/evaluation-results.md")
    p = sub.add_parser("summary")
    p.add_argument("runs", nargs="+", help="Run directories.")
    p.add_argument("--routing-results", default=None, help="routing_results.json written by the routing step.")
    p.add_argument("--judge", default=None, metavar="MODEL",
                   help="Score every report with a memo first and save the verdicts (spends money).")
    p.add_argument("--out", default=None)
    p = sub.add_parser("budget")
    p.add_argument("--a", required=True, help="Run directory.")
    p.add_argument("--b", default=None, help="Second run directory to compare with.")
    p = sub.add_parser("pairwise")
    p.add_argument("--part", choices=sorted(_PARTS), required=True)
    p.add_argument("--a", required=True, help="Run directory (for --part revision, the only one).")
    p.add_argument("--b", default=None, help="Second run directory, for --part memo or deck.")
    p.add_argument("--judge", required=True, metavar="MODEL")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--estimate", action="store_true", help="Print the pairs and an estimated cost; call nothing.")
    p.add_argument("--out", default="eval_outputs/pairwise.md")
    args = parser.parse_args()
    return {"routing": cmd_routing, "run": cmd_run, "summary": cmd_summary, "compare": cmd_compare,
            "budget": cmd_budget, "pairwise": cmd_pairwise}[args.command](args)


if __name__ == "__main__":
    raise SystemExit(main())
