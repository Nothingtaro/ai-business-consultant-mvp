"""M4: deterministic regression checks over a finished report.

No LLM call, no live cost - every check here inspects structure and the
deterministic engines' own numbers for self-contradiction. The "judge on a
different model" half of M4 lives in `scripts/run_eval_harness.py` and is
opt-in (`--judge`), so it is exercised manually against a real API key, not
in the test suite.
"""

from __future__ import annotations

from core.eval_harness import regression_check, summarize_regression_results
from core.schemas import (
    CapacityModel,
    CapacityWave,
    CriticOutput,
    DeckOutlineOutput,
    DeckSlide,
    ExecutiveMemoOutput,
    ExperimentArm,
    ExperimentDesign,
    ExperimentDesignOutput,
    FinancialModel,
    MonthlyLine,
    ProblemFramingOutput,
    ScenarioSet,
)
from tests.test_workflow_smoke import FIXTURES, business_input, stubbed_steps  # noqa: F401 - fixtures
from core.config import AppConfig
from core.workflow import run_consulting_workflow


def _monthly_line(month: int, active: float, cumulative: float) -> MonthlyLine:
    return MonthlyLine(
        month=month, new_customers=active, churned_customers=0.0, active_customers=active,
        revenue=0.0, contribution=0.0, fixed_cost=0.0, one_off_cost=0.0, marketing_cost=0.0,
        net_cash=0.0, cumulative_cash=cumulative,
    )


def _financial_model(scenario: str, final_active: float, final_cumulative: float, reported_horizon_cash: float) -> FinancialModel:
    return FinancialModel(
        scenario=scenario, currency="THB", horizon_months=1, revenue_basis="new_customer",
        price_used_per_month=100.0, price_basis_note="x",
        lines=[_monthly_line(1, final_active, final_cumulative)],
        cumulative_cash_at_horizon=reported_horizon_cash,
    )


def test_a_healthy_stubbed_report_has_no_violations(business_input, stubbed_steps):
    report = run_consulting_workflow(input_data=business_input, config=AppConfig(api_key="sk-ant-test"))
    assert regression_check(report) == []


def test_catches_an_empty_recommendation():
    report = _minimal_report(recommendation="")
    violations = regression_check(report)
    assert any("recommendation" in v for v in violations)


def test_catches_a_critic_score_outside_the_declared_range():
    report = _minimal_report()
    # CriticOutput itself enforces 1-5 via Field(ge=1, le=5) at construction,
    # so simulate a report that was deserialized from a stale/incompatible
    # record by bypassing validation on the copy the check reads.
    report.critic = CriticOutput.model_construct(overall_score=9, final_verdict="x")
    violations = regression_check(report)
    assert any("overall_score" in v for v in violations)


def test_catches_cumulative_cash_drift_between_last_line_and_reported_horizon():
    report = _minimal_report()
    report.financial_model = ScenarioSet(
        low=_financial_model("low", 10.0, 100.0, 100.0),
        base=_financial_model("base", 10.0, 100.0, 999.0),  # drift injected here
        high=_financial_model("high", 10.0, 100.0, 100.0),
    )
    violations = regression_check(report)
    assert any("cumulative_cash" in v for v in violations)


def test_catches_low_scenario_out_earning_high_scenario():
    report = _minimal_report()
    report.financial_model = ScenarioSet(
        low=_financial_model("low", 500.0, 100.0, 100.0),  # low > high: should never happen
        base=_financial_model("base", 200.0, 100.0, 100.0),
        high=_financial_model("high", 100.0, 100.0, 100.0),
    )
    violations = regression_check(report)
    assert any("Low-case" in v for v in violations)


def test_catches_onboarding_ceiling_looser_than_steady_state():
    report = _minimal_report()
    report.capacity_model = CapacityModel(
        effective_tickets_per_customer_month=1.0,
        effective_tickets_per_customer_month_onboarding=1.5,
        safe_monthly_ticket_capacity=300.0,
        max_supportable_customers_steady_state=200.0,
        max_supportable_customers_during_onboarding=250.0,  # should be <= steady state
        stop_trigger_customers=None,
        utilisation_at_stop_trigger_pct=None,
    )
    violations = regression_check(report)
    assert any("onboarding" in v.lower() for v in violations)


def test_catches_negative_wave_customers_added():
    report = _minimal_report()
    report.capacity_model = CapacityModel(
        effective_tickets_per_customer_month=1.0,
        effective_tickets_per_customer_month_onboarding=1.0,
        safe_monthly_ticket_capacity=100.0,
        max_supportable_customers_steady_state=100.0,
        max_supportable_customers_during_onboarding=100.0,
        stop_trigger_customers=None,
        utilisation_at_stop_trigger_pct=None,
        waves=[CapacityWave(wave_number=1, month=1, customers_added=-5.0, cumulative_customers=0.0, peak_utilisation_pct=0.5, safe=True)],
    )
    violations = regression_check(report)
    assert any("negative" in v.lower() for v in violations)


def test_catches_feasible_design_with_infeasibility_reasons():
    report = _minimal_report()
    inconsistent = ExperimentDesign(
        purpose="commercial_smoke_test", total_offers_required=100.0, offers_available=100.0,
        feasible=True, infeasibility_reasons=["contradiction"],
        alpha=0.05, alpha_corrected=0.05, power=0.8, achieved_power=0.8,
        minimum_detectable_effect_pp=0.03, n_per_arm_required=10, n_per_arm_planned=10, underpowered=False,
    )
    report.experiment_design = ExperimentDesignOutput(smoke_test=inconsistent, beta_test=inconsistent.model_copy(update={"infeasibility_reasons": []}))
    violations = regression_check(report)
    assert any("smoke_test" in v and "feasible" in v for v in violations)


def test_catches_a_deck_missing_required_slides():
    report = _minimal_report()
    report.deck_outline = DeckOutlineOutput(
        slides=[DeckSlide(slide_number=1, slide_id="cover", title="x", core_message="x", suggested_visual="x")],
    )
    violations = regression_check(report)
    assert any("missing required slide" in v.lower() for v in violations)


def test_summarize_regression_results_reports_pass_and_fail():
    summary = summarize_regression_results({"Case A": [], "Case B": ["bad thing"]})
    assert "Case A: PASS" in summary
    assert "Case B: FAIL" in summary
    assert "bad thing" in summary


def _minimal_report(recommendation: str = "Proceed with the pilot."):
    from core.schemas import BusinessInput, FinalConsultingReport

    return FinalConsultingReport(
        business_input=BusinessInput(
            problem="x", budget="x", geography="x", target_customers="x", constraints="x", expected_output="x",
        ),
        problem_framing=ProblemFramingOutput(decision_question="Should we launch?"),
        executive_memo=ExecutiveMemoOutput(recommendation=recommendation, financial_implications="x"),
        critic=CriticOutput(overall_score=4, final_verdict="Directionally sound."),
    )
