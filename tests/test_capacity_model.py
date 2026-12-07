"""Phase 2: the support capacity engine.

Fixes review issue 7: "300 ticket buffer / 1 ticket per customer = 300
customers" ignores handle time, escalation, repeat contacts, and onboarding
spikes. The regression case reproduces the review's own illustrative point
almost exactly: a stop trigger set at 90% of a 300-ticket buffer, using the
naive 1-ticket-per-customer assumption, actually implies about 99% real
utilisation once escalation and repeat contacts are priced in - "operationally
unsafe" in the review's own words.
"""

from __future__ import annotations

import pytest

from core.capacity_model import build_capacity_model, stop_trigger, wave_plan
from core.provenance import SourcedValue
from core.schemas import CapacityDrivers


def _sv(value):
    return SourcedValue(value=value, unit="", provenance="management_provided" if value is not None else "assumption")


def _drivers(
    *,
    monthly_ticket_buffer=300.0,
    tickets_per_customer_month=1.0,
    avg_handle_time_minutes=10.0,
    escalation_rate_pct=0.20,
    escalation_handle_time_minutes=15.0,
    repeat_contact_factor=1.0,
    onboarding_spike_multiplier=1.0,
    onboarding_months=2.0,
    target_utilisation_pct=None,
) -> CapacityDrivers:
    return CapacityDrivers(
        monthly_ticket_buffer=_sv(monthly_ticket_buffer),
        tickets_per_customer_month=_sv(tickets_per_customer_month),
        avg_handle_time_minutes=_sv(avg_handle_time_minutes),
        escalation_rate_pct=_sv(escalation_rate_pct),
        escalation_handle_time_minutes=_sv(escalation_handle_time_minutes),
        repeat_contact_factor=_sv(repeat_contact_factor),
        onboarding_spike_multiplier=_sv(onboarding_spike_multiplier),
        onboarding_months=_sv(onboarding_months),
        target_utilisation_pct=_sv(target_utilisation_pct),
    )


def test_reviewed_scenario_stop_trigger_utilisation_is_near_99_percent():
    """20% escalation rate at 1.5x handle time, no repeat contacts: exactly
    reproduces the review's own "near 99%" illustrative claim from a naive
    90%-of-buffer stop trigger."""
    inputs = _drivers()
    model = build_capacity_model(inputs)

    assert model.utilisation_at_stop_trigger_pct == pytest.approx(0.99, rel=1e-6)
    assert any("90%" in warning or "utilisation" in warning.lower() for warning in model.warnings)


def test_stop_trigger_reproduces_the_naive_270_customer_figure():
    inputs = _drivers()
    assert stop_trigger(inputs) == pytest.approx(270.0)


def test_escalation_raises_effective_tickets_per_customer():
    without_escalation = _drivers(escalation_rate_pct=0.0)
    with_escalation = _drivers(escalation_rate_pct=0.20)

    model_without = build_capacity_model(without_escalation)
    model_with = build_capacity_model(with_escalation)

    assert model_with.effective_tickets_per_customer_month > model_without.effective_tickets_per_customer_month


def test_repeat_contact_factor_raises_effective_tickets_per_customer():
    without_repeats = _drivers(repeat_contact_factor=1.0)
    with_repeats = _drivers(repeat_contact_factor=1.5)

    model_without = build_capacity_model(without_repeats)
    model_with = build_capacity_model(with_repeats)

    assert model_with.effective_tickets_per_customer_month > model_without.effective_tickets_per_customer_month


def test_utilisation_target_caps_supportable_customers():
    loose = build_capacity_model(_drivers(target_utilisation_pct=0.95))
    strict = build_capacity_model(_drivers(target_utilisation_pct=0.60))

    assert strict.max_supportable_customers_steady_state < loose.max_supportable_customers_steady_state


def test_onboarding_ceiling_lower_than_steady_state_when_spike_present():
    inputs = _drivers(onboarding_spike_multiplier=2.0)
    model = build_capacity_model(inputs)

    assert model.max_supportable_customers_during_onboarding < model.max_supportable_customers_steady_state


def test_onboarding_ceiling_equals_steady_state_when_no_spike():
    inputs = _drivers(onboarding_spike_multiplier=1.0)
    model = build_capacity_model(inputs)

    assert model.max_supportable_customers_during_onboarding == pytest.approx(
        model.max_supportable_customers_steady_state
    )


def test_wave_plan_never_exceeds_the_safe_ceiling_in_any_month():
    inputs = _drivers(target_utilisation_pct=0.85, onboarding_spike_multiplier=1.8)
    model = build_capacity_model(inputs)
    waves = wave_plan(model.max_supportable_customers_steady_state * 3, inputs)

    assert waves  # a rollout was actually produced
    for wave in waves:
        assert wave.peak_utilisation_pct <= 0.85 + 1e-6


def test_wave_plan_cumulative_customers_never_decreases():
    inputs = _drivers(onboarding_spike_multiplier=1.5)
    model = build_capacity_model(inputs)
    waves = wave_plan(model.max_supportable_customers_steady_state * 2, inputs)

    cumulative_values = [wave.cumulative_customers for wave in waves]
    assert cumulative_values == sorted(cumulative_values)


def test_no_none_propagation_crash_when_ticket_rate_missing():
    inputs = _drivers(tickets_per_customer_month=None)
    model = build_capacity_model(inputs)

    assert model.effective_tickets_per_customer_month is None
    assert model.max_supportable_customers_steady_state is None
    assert any("tickets_per_customer_month" in warning for warning in model.warnings)


def test_no_none_propagation_crash_when_buffer_missing():
    inputs = _drivers(monthly_ticket_buffer=None)
    model = build_capacity_model(inputs)

    assert model.stop_trigger_customers is None
    assert model.max_supportable_customers_steady_state is None


def test_default_target_utilisation_is_85_percent_not_99():
    inputs = _drivers(target_utilisation_pct=None)
    model = build_capacity_model(inputs)

    assert model.safe_monthly_ticket_capacity == pytest.approx(300.0 * 0.85)
