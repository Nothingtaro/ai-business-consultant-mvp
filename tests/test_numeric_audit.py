"""Phase 4 item 18: a coarse, human-review hint, not a hard gate.

See the module docstring in core/numeric_audit.py for why this is
deliberately not a proof of correctness in either direction.
"""

from __future__ import annotations

from core.numeric_audit import audit_prose_numbers
from core.schemas import (
    BusinessInput,
    DeckOutlineOutput,
    DeckSlide,
    ExecutiveMemoOutput,
    FinalConsultingReport,
    FinancialModel,
    ScenarioSet,
)


def _report(**overrides) -> FinalConsultingReport:
    base = dict(
        business_input=BusinessInput(
            problem="x", budget="x", geography="x", target_customers="x", constraints="x", expected_output="x",
        ),
    )
    base.update(overrides)
    return FinalConsultingReport(**base)


def _scenario_set_with_break_even(break_even: float) -> ScenarioSet:
    model = FinancialModel(
        scenario="base", currency="THB", horizon_months=1, revenue_basis="new_customer",
        price_used_per_month=100.0, price_basis_note="x",
        canonical_figures={"break_even_customers": break_even},
    )
    return ScenarioSet(low=model, base=model, high=model)


def test_no_canonical_figures_means_nothing_can_be_flagged():
    report = _report(
        executive_memo=ExecutiveMemoOutput(recommendation="x", financial_implications="Break-even at 2,744 customers."),
    )
    assert audit_prose_numbers(report) == {}


def test_flags_a_prose_number_that_matches_no_canonical_figure():
    report = _report(
        financial_model=_scenario_set_with_break_even(2744.0),
        executive_memo=ExecutiveMemoOutput(
            recommendation="x",
            financial_implications="Break-even is actually 9,999 customers, not what the model says.",
        ),
    )
    findings = audit_prose_numbers(report)
    assert "executive_memo.financial_implications" in findings
    assert 9999.0 in findings["executive_memo.financial_implications"]


def test_does_not_flag_a_prose_number_matching_a_canonical_figure():
    report = _report(
        financial_model=_scenario_set_with_break_even(2744.0),
        executive_memo=ExecutiveMemoOutput(
            recommendation="x",
            financial_implications="Break-even is approximately 2,744 customers.",
        ),
    )
    assert audit_prose_numbers(report) == {}


def test_tolerates_small_rounding_differences():
    report = _report(
        financial_model=_scenario_set_with_break_even(2744.4),
        executive_memo=ExecutiveMemoOutput(
            recommendation="x",
            financial_implications="Break-even is approximately 2,744 customers.",  # rounded from 2744.4
        ),
    )
    assert audit_prose_numbers(report) == {}


def test_ignores_small_numbers_below_the_magnitude_floor():
    report = _report(
        financial_model=_scenario_set_with_break_even(2744.0),
        executive_memo=ExecutiveMemoOutput(recommendation="x", financial_implications="Margin improves by 12%."),
    )
    assert audit_prose_numbers(report) == {}


def test_checks_deck_action_titles_too():
    report = _report(
        financial_model=_scenario_set_with_break_even(2744.0),
        deck_outline=DeckOutlineOutput(
            slides=[
                DeckSlide(
                    slide_number=1, slide_id="financials", title="x",
                    action_title="Base case breaks even at 5,000 subscribers",
                    core_message="x", suggested_visual="x",
                )
            ]
        ),
    )
    findings = audit_prose_numbers(report)
    assert "deck_outline.action_titles" in findings
    assert 5000.0 in findings["deck_outline.action_titles"]
