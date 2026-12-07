"""Support capacity modeling (ENHANCEMENT_PLAN.md Phase 2).

Fixes review issue 7: the report modeled capacity as
`300 ticket buffer / 1 ticket per customer = 300 customers`, ignoring average
handle time, escalation rate, repeat contacts, and onboarding spikes. The
review's own follow-on point - "using 90% of the 300-ticket buffer as a stop
trigger would place total support utilisation near 99%, which is
operationally unsafe" - is exactly what `stop_trigger` /
`utilisation_at_stop_trigger_pct` compute: the naive stop trigger evaluated
against the *effective* ticket demand once escalation and repeat contacts are
priced in, not against the naive 1-ticket-per-customer assumption that
produced it.
"""

from __future__ import annotations

from core.provenance import SourcedValue
from core.schemas import CapacityDrivers, CapacityModel, CapacityWave, EconomicsInput

_MAX_WAVE_MONTHS = 36

_DRIVER_UNITS: dict[str, str] = {
    "monthly_ticket_buffer": "tickets/month",
    "tickets_per_customer_month": "tickets/customer/month",
    "avg_handle_time_minutes": "minutes",
    "escalation_rate_pct": "%",
    "escalation_handle_time_minutes": "minutes",
    "repeat_contact_factor": "x",
    "onboarding_spike_multiplier": "x",
    "onboarding_months": "months",
    "target_utilisation_pct": "%",
}


def normalise_capacity_drivers(economics: EconomicsInput | None) -> CapacityDrivers:
    """Lock the two capacity fields the input form actually collects
    (`monthly_ticket_buffer`, `tickets_per_customer_per_month`) as
    `management_provided`; leave the rest for `agents/capacity_modeler.py` to
    propose. There is no form field for AHT, escalation, repeat contacts,
    onboarding spikes, or the target utilisation margin - review issue 7 is
    precisely that these were never asked for, so the capacity-modeler agent
    is the only source for them."""
    source = economics or EconomicsInput()
    return CapacityDrivers(
        monthly_ticket_buffer=_locked(source.monthly_ticket_buffer, "monthly_ticket_buffer"),
        tickets_per_customer_month=_locked(
            source.tickets_per_customer_per_month, "tickets_per_customer_month"
        ),
        avg_handle_time_minutes=_blank("avg_handle_time_minutes"),
        escalation_rate_pct=_blank("escalation_rate_pct"),
        escalation_handle_time_minutes=_blank("escalation_handle_time_minutes"),
        repeat_contact_factor=_blank("repeat_contact_factor"),
        onboarding_spike_multiplier=_blank("onboarding_spike_multiplier"),
        onboarding_months=_blank("onboarding_months"),
        target_utilisation_pct=_blank("target_utilisation_pct"),
    )


def missing_capacity_driver_names(drivers: CapacityDrivers) -> list[str]:
    names = (
        "monthly_ticket_buffer",
        "tickets_per_customer_month",
        "avg_handle_time_minutes",
        "escalation_rate_pct",
        "escalation_handle_time_minutes",
        "repeat_contact_factor",
        "onboarding_spike_multiplier",
        "onboarding_months",
        "target_utilisation_pct",
    )
    return [name for name in names if getattr(drivers, name).value is None]


def capacity_drivers_to_markdown(drivers: CapacityDrivers) -> str:
    lines = [
        "## Capacity Drivers",
        "",
        "| Driver | Value | Unit | Provenance |",
        "| --- | --- | --- | --- |",
    ]
    for name in _DRIVER_UNITS:
        sourced = getattr(drivers, name)
        value_text = "Not set" if sourced.value is None else f"{sourced.value:g}"
        lines.append(f"| {name} | {value_text} | {sourced.unit} | {sourced.provenance} |")
    return "\n".join(lines)


def _locked(value: float | None, name: str) -> SourcedValue:
    return SourcedValue(
        value=value,
        unit=_DRIVER_UNITS[name],
        provenance="management_provided" if value is not None else "assumption",
    )


def _blank(name: str) -> SourcedValue:
    return SourcedValue(value=None, unit=_DRIVER_UNITS[name], provenance="assumption")


def build_capacity_model(inputs: CapacityDrivers) -> CapacityModel:
    warnings: list[str] = []

    buffer = inputs.monthly_ticket_buffer.value
    target_utilisation = inputs.target_utilisation_pct.value
    if target_utilisation is None:
        target_utilisation = 0.85
        warnings.append("target_utilisation_pct not set; defaulted to 85% rather than the unsafe 99%+ implied by a 90%-of-buffer stop trigger.")

    effective_steady = _effective_tickets_per_customer(inputs, onboarding=False)
    effective_onboarding = _effective_tickets_per_customer(inputs, onboarding=True)

    safe_capacity = None if buffer is None else buffer * target_utilisation

    max_steady = _max_supportable(safe_capacity, effective_steady)
    max_onboarding = _max_supportable(safe_capacity, effective_onboarding)

    trigger = stop_trigger(inputs)
    utilisation_at_trigger = _utilisation_at_stop_trigger(inputs, trigger, effective_steady)
    if utilisation_at_trigger is not None and utilisation_at_trigger > target_utilisation:
        warnings.append(
            f"A stop trigger at 90% of the ticket buffer implies "
            f"{utilisation_at_trigger * 100:.0f}% real utilisation once escalation and repeat "
            f"contacts are counted - above the {target_utilisation * 100:.0f}% safety margin."
        )

    if effective_steady is None:
        warnings.append("tickets_per_customer_month is not set; capacity ceilings cannot be computed.")

    canonical: dict[str, float] = {}
    if effective_steady is not None:
        canonical["effective_tickets_per_customer_month"] = effective_steady
    if max_steady is not None:
        canonical["max_supportable_customers_steady_state"] = max_steady
    if max_onboarding is not None:
        canonical["max_supportable_customers_during_onboarding"] = max_onboarding
    if trigger is not None:
        canonical["stop_trigger_customers"] = trigger
    if utilisation_at_trigger is not None:
        canonical["utilisation_at_stop_trigger_pct"] = utilisation_at_trigger

    waves = wave_plan(max_onboarding or 0.0, inputs) if max_onboarding else []

    return CapacityModel(
        effective_tickets_per_customer_month=effective_steady,
        effective_tickets_per_customer_month_onboarding=effective_onboarding,
        safe_monthly_ticket_capacity=safe_capacity,
        max_supportable_customers_steady_state=max_steady,
        max_supportable_customers_during_onboarding=max_onboarding,
        stop_trigger_customers=trigger,
        utilisation_at_stop_trigger_pct=utilisation_at_trigger,
        waves=waves,
        canonical_figures=canonical,
        warnings=warnings,
    )


def _effective_tickets_per_customer(inputs: CapacityDrivers, *, onboarding: bool) -> float | None:
    """Base ticket rate inflated by repeat contacts and by the extra load an
    escalated ticket carries, then further inflated by the onboarding spike
    when modeling a newly-added cohort's first `onboarding_months`."""
    base = inputs.tickets_per_customer_month.value
    if base is None:
        return None

    repeat_factor = inputs.repeat_contact_factor.value or 1.0
    escalation_rate = inputs.escalation_rate_pct.value or 0.0
    aht = inputs.avg_handle_time_minutes.value
    escalation_aht = inputs.escalation_handle_time_minutes.value

    if aht and escalation_aht and aht > 0:
        escalation_multiplier = escalation_aht / aht
        escalation_inflation = 1 + escalation_rate * (escalation_multiplier - 1)
    else:
        escalation_inflation = 1.0

    effective = base * repeat_factor * escalation_inflation

    if onboarding:
        onboarding_multiplier = inputs.onboarding_spike_multiplier.value or 1.0
        effective *= onboarding_multiplier

    return effective


def _max_supportable(safe_capacity: float | None, effective_tickets_per_customer: float | None) -> float | None:
    if safe_capacity is None or not effective_tickets_per_customer:
        return None
    return safe_capacity / effective_tickets_per_customer


def stop_trigger(inputs: CapacityDrivers) -> float | None:
    """The naive stop-trigger customer count the review itself describes:
    90% of the ticket buffer, divided by the *base* ticket rate with no
    escalation, repeat-contact, or onboarding adjustment. This function
    reproduces that shortcut deliberately, so `utilisation_at_stop_trigger_pct`
    can show how unsafe it actually is once realistic demand is priced in."""
    buffer = inputs.monthly_ticket_buffer.value
    base_rate = inputs.tickets_per_customer_month.value
    if buffer is None or not base_rate:
        return None
    return 0.90 * buffer / base_rate


def _utilisation_at_stop_trigger(
    inputs: CapacityDrivers,
    trigger_customers: float | None,
    effective_tickets_per_customer: float | None,
) -> float | None:
    buffer = inputs.monthly_ticket_buffer.value
    if trigger_customers is None or effective_tickets_per_customer is None or not buffer:
        return None
    return (trigger_customers * effective_tickets_per_customer) / buffer


def max_supportable_customers(inputs: CapacityDrivers) -> float | None:
    """Steady-state ceiling - the number most reports want quoted once, so
    this is exposed as its own function rather than requiring callers to
    build the full model just to read one field."""
    return build_capacity_model(inputs).max_supportable_customers_steady_state


def wave_plan(target_customers: float, inputs: CapacityDrivers) -> list[CapacityWave]:
    """Simulate a month-by-month rollout to `target_customers`, respecting the
    onboarding-period ceiling every month. A cohort added in month m carries
    the onboarding-inflated ticket rate for `onboarding_months` months, then
    graduates to the steady-state rate for the rest of its life. Each wave is
    sized so that total required tickets that month - existing cohorts at
    whichever rate applies, plus the new cohort at the onboarding rate - never
    exceeds the safe capacity.
    """
    buffer = inputs.monthly_ticket_buffer.value
    target_utilisation = inputs.target_utilisation_pct.value or 0.85
    effective_steady = _effective_tickets_per_customer(inputs, onboarding=False)
    effective_onboarding = _effective_tickets_per_customer(inputs, onboarding=True)
    onboarding_months = int(inputs.onboarding_months.value or 1)

    if buffer is None or not effective_steady or not effective_onboarding or target_customers <= 0:
        return []

    safe_capacity = buffer * target_utilisation
    # Each entry: (month_added, cohort_size)
    cohorts: list[list[float]] = []
    waves: list[CapacityWave] = []
    cumulative = 0.0
    wave_number = 0

    for month in range(1, _MAX_WAVE_MONTHS + 1):
        if cumulative >= target_customers - 1e-9:
            break

        existing_demand = 0.0
        for month_added, size in cohorts:
            still_onboarding = (month - month_added) < onboarding_months
            rate = effective_onboarding if still_onboarding else effective_steady
            existing_demand += size * rate

        remaining_capacity = safe_capacity - existing_demand
        if remaining_capacity <= 0:
            # No room this month; existing cohorts already consume the safe
            # budget. Record a zero-add, unsafe-flagged wave and try again
            # next month as cohorts graduate off the onboarding rate.
            waves.append(
                CapacityWave(
                    wave_number=wave_number,
                    month=month,
                    customers_added=0.0,
                    cumulative_customers=round(cumulative, 2),
                    peak_utilisation_pct=round(existing_demand / buffer, 4),
                    safe=existing_demand / buffer <= target_utilisation,
                )
            )
            continue

        max_new = remaining_capacity / effective_onboarding
        new_customers = min(max_new, target_customers - cumulative)
        if new_customers <= 1e-9:
            continue

        wave_number += 1
        cohorts.append([month, new_customers])
        cumulative += new_customers
        peak_demand = existing_demand + new_customers * effective_onboarding
        waves.append(
            CapacityWave(
                wave_number=wave_number,
                month=month,
                customers_added=round(new_customers, 2),
                cumulative_customers=round(cumulative, 2),
                peak_utilisation_pct=round(peak_demand / buffer, 4),
                safe=peak_demand / buffer <= target_utilisation + 1e-9,
            )
        )

    return waves
