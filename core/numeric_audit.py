"""Deterministic check that a report's prose doesn't quote a number its own
computed engines never produced.

This is the ENHANCEMENT_PLAN.md Phase 3 idea (`core/numeric_audit.py`) at a
scope that matches what a regex-and-cross-reference check can actually
support honestly. The plan's original ambition - parse every numeric claim in
every agent's prose, verify its arithmetic, its unit/period, and its
agreement with every other section - is a much harder problem than this
module solves; a false negative there (an actual review issue 3-style
mismatch) is a wrong number that happens to coincide with some other
unrelated canonical figure, and a false positive is a correct, well-sourced
number that just never appears in `canonical_figures` (a business input
figure quoted back, a percentage under the size floor, a date).

What this module *is* good for: catching the concrete, previously-observed
failure mode (a number in the memo or deck that traces to nothing the engines
computed) as a **hint for human review**, not a hard gate. It is deliberately
not wired into `core/eval_harness.py::regression_check`'s pass/fail verdict -
see AUDIT_FINDINGS.md item 18 for why.
"""

from __future__ import annotations

import math
import re

from core.schemas import FinalConsultingReport

# Matches comma-grouped numbers (2,744 / 32,400,000) and bare numbers with at
# least 4 digits (2744) - short numbers (percentages, small counts, years
# under 1000) are excluded by _MIN_MAGNITUDE below, not by this pattern, so a
# 4-digit year like "2026" still needs the magnitude filter.
_NUMBER_PATTERN = re.compile(r"\b\d{1,3}(?:,\d{3})+(?:\.\d+)?\b|\b\d{4,}(?:\.\d+)?\b")

# Below this magnitude, a bare number is too likely to be a year, a percentage
# written as a whole number, or a small count to check meaningfully.
_MIN_MAGNITUDE = 1000.0

# How close a prose number must be to a canonical figure to count as a match.
_RELATIVE_TOLERANCE = 0.02


def audit_prose_numbers(report: FinalConsultingReport) -> dict[str, list[float]]:
    """Prose numbers (>= `_MIN_MAGNITUDE`) that don't match any of the
    report's own canonical figures, keyed by which text field they appeared
    in. Returns `{}` when the report has no canonical figures to check
    against (nothing can be flagged as unsupported when there is no support
    to compare to - a missing engine output is a different, already-visible
    problem) or when every number found does trace to one.
    """
    canonical = _canonical_numbers(report)
    if not canonical:
        return {}

    findings: dict[str, list[float]] = {}
    for field_name, text in _collect_prose_fields(report).items():
        if not text:
            continue
        unmatched = sorted(
            {
                value
                for value in _extract_numbers(text)
                if value >= _MIN_MAGNITUDE and not _matches_any(value, canonical)
            }
        )
        if unmatched:
            findings[field_name] = unmatched
    return findings


def _canonical_numbers(report: FinalConsultingReport) -> set[float]:
    numbers: set[float] = set()
    if report.financial_model:
        for scenario in (report.financial_model.low, report.financial_model.base, report.financial_model.high):
            numbers.update(value for value in scenario.canonical_figures.values() if isinstance(value, int | float))
    if report.capacity_model:
        numbers.update(value for value in report.capacity_model.canonical_figures.values() if isinstance(value, int | float))
    if report.experiment_design:
        for design in (report.experiment_design.smoke_test, report.experiment_design.beta_test):
            numbers.update(value for value in design.canonical_figures.values() if isinstance(value, int | float))
    return numbers


def _extract_numbers(text: str) -> list[float]:
    values = []
    for match in _NUMBER_PATTERN.finditer(text):
        try:
            values.append(float(match.group().replace(",", "")))
        except ValueError:
            continue
    return values


def _matches_any(value: float, canonical: set[float]) -> bool:
    return any(math.isclose(value, candidate, rel_tol=_RELATIVE_TOLERANCE) for candidate in canonical)


def _collect_prose_fields(report: FinalConsultingReport) -> dict[str, str]:
    fields: dict[str, str] = {}
    if report.executive_memo:
        fields["executive_memo.financial_implications"] = report.executive_memo.financial_implications
        fields["executive_memo.rationale"] = " ".join(report.executive_memo.rationale)
        fields["executive_memo.expected_impact"] = " ".join(report.executive_memo.expected_impact)
    if report.deck_outline:
        fields["deck_outline.action_titles"] = " ".join(
            slide.action_title for slide in report.deck_outline.slides if slide.action_title
        )
        # The deck prints these beside its exhibits.
        fields["deck_outline.callouts"] = " ".join(
            [bullet for slide in report.deck_outline.slides for bullet in slide.key_bullets]
            + [risk.control for risk in report.deck_outline.exhibits.risks]
        )
    if report.insight_synthesis:
        fields["insight_synthesis.key_insights"] = " ".join(report.insight_synthesis.key_insights)
    return fields
