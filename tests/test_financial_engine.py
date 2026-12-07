"""Phase 1: the deterministic financial engine.

The regression anchor throughout is the reviewed case from
`consulting_report_review.md`: existing Pro subscribers at 1,290 THB/month
upgrading to a 2,490 THB/month Premium tier, 3,500 addressable customers, 82%
gross margin, and a Year-1 cost base the review itself corrected to
32,400,000 THB. The review's own corrected arithmetic:

    incremental price     = 2,490 - 1,290            = 1,200 THB/month
    contribution / year   = 1,200 x 12 x 0.82         = 11,808 THB
    break-even customers  = 32,400,000 / 11,808       ~= 2,744
    required penetration  = 2,744 / 3,500             ~= 78%

`test_reviewed_case_reproduces_the_review_own_corrected_numbers` is the test
that proves review issue 1 (wrong revenue baseline) is fixed.
"""

from __future__ import annotations

import pytest

from core.economics_intake import normalise_economics
from core.financial_engine import (
    break_even_customers,
    build_financial_model,
    build_scenario_set,
    required_penetration_pct,
    sensitivity_1way,
    tornado,
)
from core.schemas import EconomicsInput


def _reviewed_case_drivers():
    """One-off (6.0M) + monthly fixed x 12 (1.7M x 12 = 20.4M) + marketing
    (6.0M) = 32.4M THB, matching the review's own Year-1 cost figure, and
    6.0M + 20.4M = 26.4M already exceeds the 25M budget ceiling "before
    marketing" - exactly what the review flagged.
    """
    economics = EconomicsInput(
        currency="THB",
        revenue_basis="incremental_upgrade",
        baseline_price_per_month=1290.0,
        new_price_per_month=2490.0,
        addressable_customers=3500,
        gross_margin_pct=82.0,
        one_off_investment=6_000_000.0,
        monthly_fixed_cost=1_700_000.0,
        marketing_spend_total=6_000_000.0,
        budget_ceiling=25_000_000.0,
        horizon_months=18,
        monthly_churn_pct=3.0,
        expected_conversion_pct=7.0,
        ramp_months=6,
    )
    return normalise_economics(economics)


def test_price_used_per_month_is_the_incremental_delta():
    drivers = _reviewed_case_drivers()
    model = build_financial_model(drivers, horizon_months=12, scenario="base")
    assert model.price_used_per_month == pytest.approx(1200.0)
    assert "2,490" in model.price_basis_note or "2490" in model.price_basis_note
    assert "1,290" in model.price_basis_note or "1290" in model.price_basis_note


def test_reviewed_case_reproduces_the_review_own_corrected_numbers():
    drivers = _reviewed_case_drivers()
    model = build_financial_model(drivers, horizon_months=12, scenario="base")

    assert model.contribution_per_customer_year == pytest.approx(11808.0, rel=1e-6)
    assert model.break_even_customers == pytest.approx(2744.4, rel=1e-3)
    assert model.required_penetration_pct == pytest.approx(0.7841, rel=1e-3)
    # 78% of the 3,500-customer segment, matching the review's own framing.
    assert 0.75 < model.required_penetration_pct < 0.80


def test_reviewed_case_cost_exceeds_budget_before_marketing():
    drivers = _reviewed_case_drivers()
    model = build_financial_model(drivers, horizon_months=12, scenario="base")
    # one_off + monthly_fixed*12 = 26.4M > 25M budget ceiling, and the model
    # is expected to say so rather than silently reporting a false pass.
    assert model.within_budget is False
    assert model.budget_headroom < 0


def test_model_has_full_18_month_horizon_by_default():
    drivers = _reviewed_case_drivers()
    model = build_financial_model(drivers)
    assert model.horizon_months == 18
    assert len(model.lines) == 18


def test_cost_timing_produces_month_by_month_lines_not_a_lump_sum():
    drivers = _reviewed_case_drivers()
    model = build_financial_model(drivers, horizon_months=18)
    # Cash should move month to month (cumulative_cash is not flat), which is
    # the "18-month monthly cash-flow model" the review asked for instead of
    # a single-period scenario multiplied out.
    cumulative_values = [line.cumulative_cash for line in model.lines]
    assert len(set(cumulative_values)) > 1


def test_zero_churn_active_customers_equal_cumulative_new_customers():
    economics = EconomicsInput(
        revenue_basis="new_customer",
        new_price_per_month=1000.0,
        addressable_customers=1200,
        gross_margin_pct=50.0,
        monthly_fixed_cost=1000.0,
        monthly_churn_pct=0.0,
        expected_conversion_pct=100.0,
        ramp_months=6,
    )
    drivers = normalise_economics(economics)
    model = build_financial_model(drivers, horizon_months=6)
    total_new = sum(line.new_customers for line in model.lines)
    assert model.lines[-1].active_customers == pytest.approx(total_new, rel=1e-6)


def test_full_churn_active_never_exceeds_one_months_intake():
    economics = EconomicsInput(
        revenue_basis="new_customer",
        new_price_per_month=1000.0,
        addressable_customers=1200,
        gross_margin_pct=50.0,
        monthly_churn_pct=100.0,
        expected_conversion_pct=100.0,
        ramp_months=6,
    )
    drivers = normalise_economics(economics)
    model = build_financial_model(drivers, horizon_months=6)
    monthly_intake = 1200 / 6
    for line in model.lines:
        assert line.active_customers <= monthly_intake + 1e-6


def test_cost_timing_changes_peak_funding_need_not_cumulative_at_horizon():
    economics = EconomicsInput(
        revenue_basis="new_customer",
        new_price_per_month=1000.0,
        addressable_customers=1200,
        gross_margin_pct=50.0,
        monthly_churn_pct=2.0,
        expected_conversion_pct=100.0,
        ramp_months=6,
        one_off_investment=600000.0,
    )
    drivers_fast_spend = normalise_economics(economics)
    drivers_fast_spend.costs.investment_spread_months.value = 1
    drivers_slow_spend = drivers_fast_spend.model_copy(deep=True)
    drivers_slow_spend.costs.investment_spread_months.value = 6

    fast_model = build_financial_model(drivers_fast_spend, horizon_months=12)
    slow_model = build_financial_model(drivers_slow_spend, horizon_months=12)

    assert fast_model.cumulative_cash_at_horizon == pytest.approx(slow_model.cumulative_cash_at_horizon, rel=1e-6)
    assert fast_model.peak_funding_need != slow_model.peak_funding_need


def test_break_even_decreases_as_price_rises():
    drivers = _reviewed_case_drivers()
    low_price = break_even_customers(drivers, 12)
    higher = drivers.model_copy(deep=True)
    higher.price_per_customer_month.value = drivers.price_per_customer_month.value * 2
    high_price = break_even_customers(higher, 12)
    assert high_price < low_price


def test_break_even_increases_with_fixed_cost():
    drivers = _reviewed_case_drivers()
    base = break_even_customers(drivers, 12)
    higher_fixed = drivers.model_copy(deep=True)
    higher_fixed.costs.monthly_fixed_cost.value *= 2
    higher = break_even_customers(higher_fixed, 12)
    assert higher > base


def test_required_penetration_pct_none_when_addressable_missing():
    assert required_penetration_pct(2744.0, None) is None


def test_sensitivity_1way_returns_requested_number_of_points():
    drivers = _reviewed_case_drivers()
    points = sensitivity_1way(drivers, "gross_margin_pct", 0.5, 0.9, steps=5)
    assert len(points) == 5
    assert points[0].driver_value == pytest.approx(0.5)
    assert points[-1].driver_value == pytest.approx(0.9)


def test_tornado_orders_bars_by_absolute_impact():
    drivers = _reviewed_case_drivers()
    bars = tornado(
        drivers,
        ("price_per_customer_month", "gross_margin_pct", "costs.monthly_fixed_cost"),
    )
    impacts = [bar.impact for bar in bars]
    assert impacts == sorted(impacts, reverse=True)


def test_tornado_skips_drivers_with_no_value_without_crashing():
    drivers = _reviewed_case_drivers()
    bars = tornado(drivers, ("ramp.offers_per_month", "price_per_customer_month"))
    driver_names = {bar.driver for bar in bars}
    assert "ramp.offers_per_month" not in driver_names
    assert "price_per_customer_month" in driver_names


def test_build_scenario_set_returns_low_base_high():
    drivers = _reviewed_case_drivers()
    scenario_set = build_scenario_set(drivers)
    assert scenario_set.low.scenario == "low"
    assert scenario_set.base.scenario == "base"
    assert scenario_set.high.scenario == "high"
    # Low scenario (lower conversion, higher churn) should not out-earn high
    # scenario's steady-state customer count.
    assert scenario_set.low.lines[-1].active_customers <= scenario_set.high.lines[-1].active_customers


def test_scenario_conversion_scaling_reaches_the_fixed_pool_intake_path():
    """M1 regression guard.

    `_reviewed_case_drivers()` is the fixed-pool acquisition mode (steady-state
    from addressable_customers x conversion_pct, no offers_per_month) - the
    exact shape every form-supplied economics case takes. Before the fix,
    `_apply_scenario` only rescaled steady-state customers when
    `offers_per_month` was set, so this mode's low/base/high scenarios had
    byte-identical month-1 intake and differed only through churn. This
    asserts intake itself moves with the scenario's conversion multiplier.
    """
    drivers = _reviewed_case_drivers()
    scenario_set = build_scenario_set(drivers)

    low_intake = scenario_set.low.lines[0].new_customers
    base_intake = scenario_set.base.lines[0].new_customers
    high_intake = scenario_set.high.lines[0].new_customers

    assert low_intake < base_intake < high_intake
    # The scenario multipliers are 0.7 / 1.0 / 1.3 on conversion_pct.
    # `MonthlyLine.new_customers` is rounded to 2 decimals, so allow for that.
    assert low_intake == pytest.approx(base_intake * 0.7, abs=0.02)
    assert high_intake == pytest.approx(base_intake * 1.3, abs=0.02)


def test_display_figures_mark_assumption_derived_numbers_as_illustrative():
    drivers = normalise_economics(None)
    drivers.price_per_customer_month.value = 500.0
    drivers.gross_margin_pct.value = 0.5
    drivers.costs.monthly_fixed_cost.value = 1000.0
    model = build_financial_model(drivers, horizon_months=6)
    assert any("illustrative" in text for text in model.display_figures.values())


def test_display_figures_catch_an_assumption_led_demand_curve_even_with_locked_price_and_cost():
    """M2 regression guard.

    Before the fix, `_display_figures` only checked price/margin/cost
    provenance. A run with every one of those management_provided but churn,
    addressable customers, and conversion still model-assumed printed
    break-even and cash figures with full precision and no "illustrative"
    label - even though the entire demand curve behind them was a guess.
    """
    drivers = normalise_economics(None)
    drivers.price_per_customer_month.value = 500.0
    drivers.price_per_customer_month.provenance = "management_provided"
    drivers.gross_margin_pct.value = 0.5
    drivers.gross_margin_pct.provenance = "management_provided"
    drivers.costs.monthly_fixed_cost.value = 1000.0
    drivers.costs.monthly_fixed_cost.provenance = "management_provided"
    # Demand side is left as the model-assumed defaults normalise_economics(None)
    # produces: churn, addressable_customers, and the ramp are all unresolved
    # ("assumption" provenance, value None until an agent fills them).
    drivers.ramp.steady_state_customers.value = 100.0
    drivers.ramp.steady_state_customers.provenance = "assumption"
    drivers.ramp.ramp_months.value = 3.0
    drivers.ramp.ramp_months.provenance = "assumption"

    model = build_financial_model(drivers, horizon_months=6)

    assert any("illustrative" in text for text in model.display_figures.values())


def test_display_figures_do_not_flag_the_unused_acquisition_mode():
    """The inverse of the M2 fix: the ramp mode NOT in use (offers/conversion,
    when steady-state is what's actually driving the cohort) is structurally
    always unset and must not drag every figure down to "illustrative" on its
    own when every driver that actually matters is management-provided."""
    drivers = normalise_economics(None)
    drivers.price_per_customer_month.value = 500.0
    drivers.price_per_customer_month.provenance = "management_provided"
    drivers.gross_margin_pct.value = 0.5
    drivers.gross_margin_pct.provenance = "management_provided"
    drivers.monthly_churn_pct.value = 0.02
    drivers.monthly_churn_pct.provenance = "management_provided"
    drivers.addressable_customers.value = 1000.0
    drivers.addressable_customers.provenance = "management_provided"
    drivers.costs.monthly_fixed_cost.value = 1000.0
    drivers.costs.monthly_fixed_cost.provenance = "management_provided"
    drivers.ramp.steady_state_customers.value = 100.0
    drivers.ramp.steady_state_customers.provenance = "management_provided"
    drivers.ramp.ramp_months.value = 3.0
    drivers.ramp.ramp_months.provenance = "management_provided"
    # Every other cost driver: lock down at zero rather than leaving it
    # "assumption"-unset, so this test isolates exactly one thing - that the
    # unused ramp mode (offers/conversion) doesn't poison the label.
    for sourced in (
        drivers.costs.one_off_investment,
        drivers.costs.investment_spread_months,
        drivers.costs.marketing_spend_total,
        drivers.costs.marketing_spread_months,
        drivers.costs.variable_cost_per_customer_month,
        drivers.costs.budget_ceiling,
    ):
        sourced.value = 0.0
        sourced.provenance = "management_provided"
    drivers.costs.investment_spread_months.value = 1.0
    drivers.costs.marketing_spread_months.value = 1.0
    # offers_per_month / conversion_pct are the unused mode - left at their
    # structural default (None, "assumption") and must not poison the label.

    model = build_financial_model(drivers, horizon_months=6)

    assert not any("illustrative" in text for text in model.display_figures.values())


def test_without_a_price_no_cash_figure_is_reported():
    """No price, no revenue: a payback in month 1 and a funding need of zero
    would look computed and mean nothing, so neither is reported."""
    drivers = normalise_economics(None)
    model = build_financial_model(drivers, horizon_months=6)
    assert model.break_even_customers is None
    assert model.payback_month is None
    assert model.peak_funding_need is None and model.cumulative_cash_at_horizon is None
    assert model.lines == []
    assert not {"cumulative_cash_at_horizon", "peak_funding_need", "total_cost_over_horizon"} & set(model.canonical_figures)
    assert any("not computed" in warning for warning in model.warnings)


def test_without_a_price_known_costs_still_meet_the_budget_check():
    drivers = normalise_economics(EconomicsInput(one_off_investment=600_000.0, budget_ceiling=500_000.0))
    model = build_financial_model(drivers, horizon_months=6)
    assert model.payback_month is None and model.lines == []
    assert model.canonical_figures["total_cost_over_horizon"] == 600_000.0
    assert model.within_budget is False
