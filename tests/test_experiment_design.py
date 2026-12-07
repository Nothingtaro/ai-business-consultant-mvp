"""Phase 2: pilot and pricing-experiment design.

The two regression cases are the review's own numbers verbatim:

  issue 4: "500 x 7% = 35 customers... to obtain 250 customers at 7%
  conversion requires about 3,571 offers." The pilot cannot use a 300-500
  offer sample and expect 200-300 customers simultaneously.

  issue 5: "testing three prices with only 300-500 total offers would
  produce approximately 100-167 customers per price group... too small to
  estimate price elasticity, segment differences, churn, or support load
  reliably."
"""

from __future__ import annotations

import pytest

from core.capacity_model import build_capacity_model
from core.experiment_design import (
    achieved_power,
    bonferroni_alpha,
    design_commercial_smoke_test,
    design_product_beta,
    reconcile,
    required_offers,
    sample_size_per_arm,
)
from core.provenance import SourcedValue
from core.schemas import CapacityDrivers, ExperimentArm, ExperimentIntent


def _sv(value):
    return SourcedValue(value=value, unit="", provenance="management_provided" if value is not None else "assumption")


def test_required_offers_matches_the_reviewed_case():
    assert required_offers(250, 0.07) == pytest.approx(3571.43, rel=1e-3)


def test_reviewed_pilot_configuration_is_infeasible():
    """500 offers, 7% conversion, 250-customer target - the review's own
    inconsistent pilot design."""
    intent = ExperimentIntent(
        purpose="commercial_smoke_test",
        hypothesis_under_test="Existing Pro subscribers will upgrade to Premium.",
        target_customers=250,
        expected_conversion_pct=0.07,
        offers_available=500,
    )
    design = design_commercial_smoke_test(intent)

    assert design.feasible is False
    assert design.infeasibility_reasons
    reason = design.infeasibility_reasons[0]
    assert "3,571" in reason or "3571" in reason
    assert "500" in reason
    assert "250" in reason or "35" in reason


def test_reconcile_is_empty_when_offers_and_target_agree():
    intent = ExperimentIntent(
        purpose="commercial_smoke_test",
        hypothesis_under_test="x",
        target_customers=35,
        expected_conversion_pct=0.07,
        offers_available=500,
    )
    assert reconcile(intent) == []


def test_three_price_arms_over_500_offers_is_underpowered():
    """The review's own second infeasible configuration: three prices tested
    across only 500 total offers."""
    intent = ExperimentIntent(
        purpose="commercial_smoke_test",
        hypothesis_under_test="Price sensitivity across three tiers.",
        target_customers=35,
        expected_conversion_pct=0.08,
        offers_available=500,
        arms=[
            ExperimentArm(name="Price A", price=1990.0),
            ExperimentArm(name="Price B", price=2490.0),
            ExperimentArm(name="Price C", price=2990.0),
        ],
    )
    design = design_commercial_smoke_test(intent)

    assert design.underpowered is True
    assert design.n_per_arm_required > design.n_per_arm_planned
    assert design.achieved_power < design.power


def test_sample_size_rises_as_minimum_detectable_effect_falls():
    large_effect = sample_size_per_arm(0.08, 0.05, 0.05, 0.80)
    small_effect = sample_size_per_arm(0.08, 0.01, 0.05, 0.80)
    assert small_effect > large_effect


def test_bonferroni_correction_raises_required_sample_size_with_more_arms():
    alpha_two_arms = bonferroni_alpha(0.05, 2)
    alpha_four_arms = bonferroni_alpha(0.05, 4)
    assert alpha_four_arms < alpha_two_arms

    n_two = sample_size_per_arm(0.08, 0.03, alpha_two_arms, 0.80)
    n_four = sample_size_per_arm(0.08, 0.03, alpha_four_arms, 0.80)
    assert n_four > n_two


def test_achieved_power_and_sample_size_are_consistent_at_the_boundary():
    baseline, mde, alpha, power = 0.08, 0.03, 0.05, 0.80
    required = sample_size_per_arm(baseline, mde, alpha, power)
    achieved_at_required = achieved_power(required, baseline, mde, alpha)
    achieved_below_required = achieved_power(required - 50, baseline, mde, alpha)

    assert achieved_at_required >= power - 0.02
    assert achieved_below_required < achieved_at_required


def test_single_arm_smoke_test_is_not_penalised_by_multiple_comparisons():
    intent = ExperimentIntent(
        purpose="commercial_smoke_test",
        hypothesis_under_test="x",
        target_customers=35,
        expected_conversion_pct=0.07,
        offers_available=500,
    )
    design = design_commercial_smoke_test(intent)
    assert design.alpha_corrected == pytest.approx(0.05)


def test_product_beta_is_capped_by_capacity_ceiling():
    capacity_inputs = CapacityDrivers(
        monthly_ticket_buffer=_sv(300.0),
        tickets_per_customer_month=_sv(1.0),
        avg_handle_time_minutes=_sv(10.0),
        escalation_rate_pct=_sv(0.20),
        escalation_handle_time_minutes=_sv(15.0),
        repeat_contact_factor=_sv(1.0),
        onboarding_spike_multiplier=_sv(1.5),
        onboarding_months=_sv(2.0),
        target_utilisation_pct=_sv(0.85),
    )
    capacity = build_capacity_model(capacity_inputs)

    intent = ExperimentIntent(
        purpose="product_beta",
        hypothesis_under_test="Beta cohort can be supported without breaching capacity.",
        target_customers=capacity.max_supportable_customers_during_onboarding * 2,
        expected_conversion_pct=0.5,
        offers_available=capacity.max_supportable_customers_during_onboarding * 2,
    )
    design = design_product_beta(intent, capacity)

    assert design.feasible is False
    assert design.capacity_constrained_ceiling == pytest.approx(capacity.max_supportable_customers_during_onboarding)
    assert any("capacity" in reason.lower() for reason in design.infeasibility_reasons)


def test_product_beta_within_capacity_is_feasible_on_capacity_grounds():
    capacity_inputs = CapacityDrivers(
        monthly_ticket_buffer=_sv(300.0),
        tickets_per_customer_month=_sv(1.0),
        avg_handle_time_minutes=_sv(10.0),
        escalation_rate_pct=_sv(0.20),
        escalation_handle_time_minutes=_sv(15.0),
        repeat_contact_factor=_sv(1.0),
        onboarding_spike_multiplier=_sv(1.5),
        onboarding_months=_sv(2.0),
        target_utilisation_pct=_sv(0.85),
    )
    capacity = build_capacity_model(capacity_inputs)
    ceiling = capacity.max_supportable_customers_during_onboarding

    intent = ExperimentIntent(
        purpose="product_beta",
        hypothesis_under_test="x",
        target_customers=ceiling * 0.5,
        expected_conversion_pct=0.5,
        offers_available=ceiling,
    )
    design = design_product_beta(intent, capacity)
    assert not any("capacity" in reason.lower() for reason in design.infeasibility_reasons)


def test_statistical_parameters_default_to_the_engine_constants():
    """M5 baseline: no override means the previous hardcoded behavior."""
    intent = ExperimentIntent(
        purpose="commercial_smoke_test",
        hypothesis_under_test="x",
        target_customers=100,
        expected_conversion_pct=0.1,
        offers_available=1000,
    )
    design = design_commercial_smoke_test(intent)
    assert design.alpha == 0.05
    assert design.power == 0.80
    assert design.minimum_detectable_effect_pp == 0.03


def test_statistical_parameters_are_overridable():
    """M5: an expert user can widen or narrow alpha/power/MDE per business,
    rather than being stuck with a fixed 3pp MDE that may be unrealistic for
    their conversion baseline."""
    intent = ExperimentIntent(
        purpose="commercial_smoke_test",
        hypothesis_under_test="x",
        target_customers=100,
        expected_conversion_pct=0.1,
        offers_available=1000,
    )
    design = design_commercial_smoke_test(intent, alpha=0.10, power=0.90, mde_pp=0.05)
    assert design.alpha == 0.10
    assert design.power == 0.90
    assert design.minimum_detectable_effect_pp == 0.05
    # A wider MDE against the same offer pool requires fewer customers per
    # arm to detect, so it should read as less underpowered (or not
    # underpowered) than the tighter default would for the same inputs.
    default_design = design_commercial_smoke_test(intent)
    assert design.n_per_arm_required <= default_design.n_per_arm_required


def test_agent_only_overrides_the_statistical_parameters_actually_set():
    from agents.experiment_designer import _stat_param_overrides
    from core.schemas import EconomicsInput

    assert _stat_param_overrides(None) == {}
    assert _stat_param_overrides(EconomicsInput()) == {}
    assert _stat_param_overrides(EconomicsInput(experiment_alpha=0.10)) == {"alpha": 0.10}
    assert _stat_param_overrides(
        EconomicsInput(experiment_alpha=0.10, experiment_power=0.9, experiment_mde_pp=0.05)
    ) == {"alpha": 0.10, "power": 0.9, "mde_pp": 0.05}
