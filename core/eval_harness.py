"""Minimal per-run evaluation: deterministic regression checks plus an
optional LLM-judge pass.

AUDIT_FINDINGS.md finding M4: the only existing quality signal was a manual
1-5 slider filled in by a human, plus the critic agent - which grades the
same pipeline it is part of, a structural self-evaluation bias the README
already names as a known weakness. This module does not fix that bias (a
judge on a different, ideally stronger model reduces it but does not remove
it - the judge and the pipeline still share training data and blind spots).
What it adds is a check that runs on every report, costs nothing, and cannot
be talked out of finding a problem: `regression_check` inspects the report's
own structure and its deterministic engine outputs for internal
contradictions - the kind of thing `core/numeric_audit.py` (referenced in
ENHANCEMENT_PLAN.md, not yet built) would eventually check at the per-claim
level. This is a coarser, cheaper first pass at the same idea.

`scripts/run_eval_harness.py` is the CLI. It defaults to replaying recorded
demo runs (`examples/runs/`, no cost); an LLM-judge pass is opt-in and spends
real money on a live model call, so it is never run automatically.
"""

from __future__ import annotations

import math

from core.schemas import CriticOutput, FinalConsultingReport


def regression_check(report: FinalConsultingReport) -> list[str]:
    """Structural and numeric invariants a decision-ready report must satisfy.

    Returns a list of violated invariants - empty means every check passed.
    Every check here is deterministic: no LLM call, no judgment call, just
    "does this report contradict itself or its own computed numbers."
    """
    violations: list[str] = []
    violations.extend(_check_core_sections_present(report))
    violations.extend(_check_critic_score_bounds(report))
    violations.extend(_check_financial_model_consistency(report))
    violations.extend(_check_capacity_model_consistency(report))
    violations.extend(_check_experiment_design_consistency(report))
    violations.extend(_check_deck_outline_covers_required_slides(report))
    return violations


def _check_core_sections_present(report: FinalConsultingReport) -> list[str]:
    violations = []
    if report.problem_framing is None or not report.problem_framing.decision_question.strip():
        violations.append("Missing or empty decision_question in problem_framing.")
    if report.executive_memo is None or not report.executive_memo.recommendation.strip():
        violations.append("Missing or empty recommendation in executive_memo.")
    if report.critic is None:
        violations.append("Missing critic review.")
    return violations


def _check_critic_score_bounds(report: FinalConsultingReport) -> list[str]:
    if report.critic is None:
        return []
    violations = []
    score = report.critic.overall_score
    if not (1 <= score <= 5):
        violations.append(f"critic.overall_score={score} is outside the declared 1-5 range.")
    if not report.critic.final_verdict.strip():
        violations.append("critic.final_verdict is empty.")
    return violations


def _check_financial_model_consistency(report: FinalConsultingReport) -> list[str]:
    if report.financial_model is None:
        return []
    violations = []
    for scenario_name in ("low", "base", "high"):
        model = getattr(report.financial_model, scenario_name)
        for figure_name, value in model.canonical_figures.items():
            if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
                violations.append(f"{scenario_name}.canonical_figures[{figure_name}] is {value!r}.")
        if model.lines:
            # Cumulative cash on the last line must equal the model's own
            # reported cumulative_cash_at_horizon - this is the same figure
            # computed two ways (running total during the loop, and read back
            # from the last line), so a mismatch means the two have drifted.
            last_line_cash = model.lines[-1].cumulative_cash
            if model.cumulative_cash_at_horizon is not None and not math.isclose(
                last_line_cash, model.cumulative_cash_at_horizon, rel_tol=1e-6, abs_tol=1.0
            ):
                violations.append(
                    f"{scenario_name}: last line cumulative_cash ({last_line_cash}) does not match "
                    f"cumulative_cash_at_horizon ({model.cumulative_cash_at_horizon})."
                )
    # Low case should never out-earn high case at the horizon - this is the
    # scenario-ordering invariant M1's fix restored.
    low_final = report.financial_model.low.lines[-1].active_customers if report.financial_model.low.lines else None
    high_final = report.financial_model.high.lines[-1].active_customers if report.financial_model.high.lines else None
    if low_final is not None and high_final is not None and low_final > high_final:
        violations.append(f"Low-case active_customers ({low_final}) exceeds high-case ({high_final}) at the horizon.")
    return violations


def _check_capacity_model_consistency(report: FinalConsultingReport) -> list[str]:
    if report.capacity_model is None:
        return []
    violations = []
    model = report.capacity_model
    steady = model.max_supportable_customers_steady_state
    onboarding = model.max_supportable_customers_during_onboarding
    if steady is not None and onboarding is not None and onboarding > steady:
        # Onboarding tickets are always inflated relative to steady state
        # (repeat contacts, escalation, the onboarding spike itself), so the
        # onboarding-period ceiling can never be looser than the steady-state one.
        violations.append(
            f"max_supportable_customers_during_onboarding ({onboarding}) exceeds "
            f"max_supportable_customers_steady_state ({steady})."
        )
    for wave in model.waves:
        if wave.customers_added < 0:
            violations.append(f"Wave {wave.wave_number} has negative customers_added ({wave.customers_added}).")
    return violations


def _check_experiment_design_consistency(report: FinalConsultingReport) -> list[str]:
    if report.experiment_design is None:
        return []
    violations = []
    for name in ("smoke_test", "beta_test"):
        design = getattr(report.experiment_design, name)
        if design.feasible and design.infeasibility_reasons:
            violations.append(f"{name} is marked feasible but lists infeasibility_reasons: {design.infeasibility_reasons}")
        if not design.feasible and not design.infeasibility_reasons:
            violations.append(f"{name} is marked infeasible but lists no infeasibility_reasons.")
    return violations


_REQUIRED_DECK_SLIDE_IDS = (
    "cover",
    "executive_summary",
    "decision_context",
    "issue_tree",
    "hypotheses",
    "evidence_status",
    "driver_tree",
    "financials",
    "options",
    "recommendation",
    "risks",
    "roadmap",
    "takeaways",
)


def _check_deck_outline_covers_required_slides(report: FinalConsultingReport) -> list[str]:
    if report.deck_outline is None or not report.deck_outline.slides:
        return []
    present_ids = {slide.slide_id.strip().lower() for slide in report.deck_outline.slides}
    missing = [slide_id for slide_id in _REQUIRED_DECK_SLIDE_IDS if slide_id not in present_ids]
    if missing:
        return [f"Deck outline is missing required slide id(s): {', '.join(missing)}."]
    return []


def summarize_regression_results(results: dict[str, list[str]]) -> str:
    """One-line-per-case summary for the CLI and for a saved eval record."""
    lines = []
    for case_name, violations in results.items():
        status = "PASS" if not violations else f"FAIL ({len(violations)} violation(s))"
        lines.append(f"{case_name}: {status}")
        lines.extend(f"  - {violation}" for violation in violations)
    return "\n".join(lines)
