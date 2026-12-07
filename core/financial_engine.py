"""The deterministic financial engine (ENHANCEMENT_PLAN.md Phase 1).

The governing principle for the whole enhancement plan: the LLM proposes
drivers, Python decides numbers. No revenue, margin, break-even, or cash-flow
figure in this module comes from a language model - every one is arithmetic
over `EconomicsDrivers`, which is itself either user-supplied
(`management_provided`), computed, or an explicitly labelled `assumption`.

This module is the direct fix for three of the review's findings:

  issue 1: the report used the full Premium price where the target customers
  were existing Pro subscribers, so it should have used the incremental
  upgrade delta instead. `price_used_per_month` / `price_basis_note` make that
  correction structural rather than something a prompt has to remember.

  issue 2: an 18-month conclusion was drawn from a 12-month model.
  `build_financial_model` produces a real month-by-month cohort model over
  whatever horizon is requested, with cash timing, not a single-period
  scenario multiplied out.

  issue 3: numbers disagreed across sections because nothing recomputed them.
  `canonical_figures` is the one place every other agent's prose is checked
  against (`core/numeric_audit.py`, Phase 3).
"""

from __future__ import annotations

from core.provenance import SourcedValue, format_sourced, worst_provenance
from core.schemas import (
    CostProfile,
    EconomicsDrivers,
    FinancialModel,
    MonthlyLine,
    RampProfile,
    ScenarioSet,
    SensitivityPoint,
    TornadoBar,
)

# Scenario multipliers applied to the demand-side ratios. Price, cost, and
# margin are held constant across scenarios by design: the review's
# complaint was about baseline correctness and cash timing, not about
# pretending price is uncertain. Conversion and churn are the drivers that
# genuinely swing between an optimistic and a conservative read of the same
# assumptions.
_SCENARIO_MULTIPLIERS: dict[str, dict[str, float]] = {
    "low": {"conversion_pct": 0.7, "monthly_churn_pct": 1.3},
    "base": {},
    "high": {"conversion_pct": 1.3, "monthly_churn_pct": 0.7},
}

# Dotted driver paths usable with `sensitivity_1way` / `tornado`, matching the
# names `core/economics_intake.py::missing_driver_names` already uses.
_DOTTED_DRIVER_PATHS = (
    "price_per_customer_month",
    "baseline_price_per_month",
    "addressable_customers",
    "gross_margin_pct",
    "monthly_churn_pct",
    "ramp.ramp_months",
    "ramp.conversion_pct",
    "ramp.offers_per_month",
    "ramp.steady_state_customers",
    "costs.one_off_investment",
    "costs.investment_spread_months",
    "costs.monthly_fixed_cost",
    "costs.marketing_spend_total",
    "costs.marketing_spread_months",
    "costs.variable_cost_per_customer_month",
    "costs.budget_ceiling",
)


def build_financial_model(
    drivers: EconomicsDrivers,
    *,
    horizon_months: int | None = None,
    scenario: str = "base",
) -> FinancialModel:
    """Build one scenario's full monthly cohort cash model."""
    months = horizon_months or drivers.horizon_months
    scenario_drivers = _apply_scenario(drivers, scenario)

    price = scenario_drivers.price_per_customer_month
    margin = scenario_drivers.gross_margin_pct
    churn = scenario_drivers.monthly_churn_pct
    variable_cost = scenario_drivers.costs.variable_cost_per_customer_month

    warnings: list[str] = []
    # Without a price there is no revenue, so a cash line would be costs alone
    # (or all zeros): payback, peak funding and cash at the horizon would look
    # computed and mean nothing. They are left unset, and so are the lines.
    revenue_known = price.value is not None
    if not revenue_known:
        warnings.append("price_per_customer_month is not set; revenue cannot be computed, so payback, "
                        "peak funding and cash are not computed.")

    cohorts = _customer_cohorts(scenario_drivers.ramp, churn, months, warnings)
    cost_schedule = _cost_schedule(scenario_drivers.costs, months)

    lines: list[MonthlyLine] = []
    cumulative_cash = 0.0
    for index in range(months):
        month = index + 1
        new_customers, churned_customers, active_customers = cohorts[index]
        revenue = _monthly_revenue(active_customers, price)
        contribution = _monthly_contribution(revenue, margin, variable_cost, active_customers)
        one_off_cost, marketing_cost, fixed_cost = cost_schedule[index]
        net_cash = contribution - fixed_cost - one_off_cost - marketing_cost
        cumulative_cash += net_cash
        lines.append(
            MonthlyLine(
                month=month,
                new_customers=round(new_customers, 2),
                churned_customers=round(churned_customers, 2),
                active_customers=round(active_customers, 2),
                revenue=round(revenue, 2),
                contribution=round(contribution, 2),
                fixed_cost=round(fixed_cost, 2),
                one_off_cost=round(one_off_cost, 2),
                marketing_cost=round(marketing_cost, 2),
                net_cash=round(net_cash, 2),
                cumulative_cash=round(cumulative_cash, 2),
            )
        )

    payback_month = _payback_month(lines) if revenue_known else None
    peak_funding_need = _peak_funding_need(lines)
    break_even = break_even_customers(scenario_drivers, months)
    addressable = scenario_drivers.addressable_customers.value
    penetration = required_penetration_pct(break_even, addressable)
    contribution_per_year = _contribution_per_customer_year(price, margin, variable_cost)

    budget_ceiling = scenario_drivers.costs.budget_ceiling.value
    total_cost = _total_cost_over_horizon(scenario_drivers.costs, months)
    budget_headroom = None if budget_ceiling is None or total_cost is None else budget_ceiling - total_cost
    within_budget = None if budget_ceiling is None or total_cost is None else total_cost <= budget_ceiling

    price_basis_note = _price_basis_note(scenario_drivers)

    canonical: dict[str, float] = {}
    if price.value is not None:
        canonical["price_used_per_month"] = price.value
    if break_even is not None:
        canonical["break_even_customers"] = break_even
    if penetration is not None:
        canonical["required_penetration_pct"] = penetration
    if contribution_per_year is not None:
        canonical["contribution_per_customer_year"] = contribution_per_year
    if revenue_known:
        canonical["cumulative_cash_at_horizon"] = cumulative_cash
        canonical["peak_funding_need"] = peak_funding_need
    if total_cost is not None:
        canonical["total_cost_over_horizon"] = total_cost

    display = _display_figures(scenario_drivers, canonical)

    return FinancialModel(
        scenario=scenario,
        currency=scenario_drivers.currency,
        horizon_months=months,
        revenue_basis=scenario_drivers.revenue_basis,
        price_used_per_month=price.value,
        price_basis_note=price_basis_note,
        lines=lines if revenue_known else [],
        break_even_customers=break_even,
        payback_month=payback_month,
        cumulative_cash_at_horizon=round(cumulative_cash, 2) if revenue_known else None,
        peak_funding_need=round(peak_funding_need, 2) if revenue_known else None,
        contribution_per_customer_year=contribution_per_year,
        required_penetration_pct=penetration,
        budget_headroom=budget_headroom,
        within_budget=within_budget,
        canonical_figures=canonical,
        display_figures=display,
        warnings=warnings,
    )


def build_scenario_set(drivers: EconomicsDrivers) -> ScenarioSet:
    low = build_financial_model(drivers, scenario="low")
    base = build_financial_model(drivers, scenario="base")
    high = build_financial_model(drivers, scenario="high")
    tornado_bars = tornado(drivers, _DOTTED_DRIVER_PATHS)
    return ScenarioSet(low=low, base=base, high=high, tornado=tornado_bars, two_way=None)


def break_even_customers(drivers: EconomicsDrivers, horizon_months: int) -> float | None:
    """Total cost over the horizon divided by per-customer contribution over
    the same horizon. This is a static approximation - it assumes a steady
    population rather than the ramp/churn curve `build_financial_model` uses -
    which is deliberate: it is the same simplification the review's own
    corrected arithmetic used (32.4M / 11,808 THB), so this function is the
    regression anchor for that correction.
    """
    price = drivers.price_per_customer_month.value
    margin = drivers.gross_margin_pct.value
    variable_cost = drivers.costs.variable_cost_per_customer_month.value
    total_cost = _total_cost_over_horizon(drivers.costs, horizon_months)

    if price is None or total_cost is None or horizon_months <= 0:
        return None

    if variable_cost is not None:
        contribution_per_month = price - variable_cost
    elif margin is not None:
        contribution_per_month = price * margin
    else:
        return None

    if contribution_per_month <= 0:
        return None

    return total_cost / (contribution_per_month * horizon_months)


def required_penetration_pct(break_even: float | None, addressable: float | None) -> float | None:
    if break_even is None or addressable in (None, 0):
        return None
    return break_even / addressable


def sensitivity_1way(
    drivers: EconomicsDrivers,
    driver_name: str,
    low: float,
    high: float,
    steps: int,
) -> list[SensitivityPoint]:
    if steps < 2:
        steps = 2
    points: list[SensitivityPoint] = []
    for index in range(steps):
        fraction = index / (steps - 1)
        value = low + (high - low) * fraction
        varied = _set_driver(drivers, driver_name, value)
        break_even = break_even_customers(varied, drivers.horizon_months)
        points.append(SensitivityPoint(driver_value=value, break_even_customers=break_even))
    return points


def tornado(drivers: EconomicsDrivers, driver_names: tuple[str, ...], spread_pct: float = 0.2) -> list[TornadoBar]:
    """One bar per driver named in `driver_names`, sorted by descending
    absolute impact on `break_even_customers`. Drivers with no current value
    (still an unresolved assumption) are skipped rather than raising - a
    tornado chart cannot vary a driver that has no baseline to vary around."""
    bars: list[TornadoBar] = []
    for name in driver_names:
        current = _get_driver(drivers, name)
        if current is None or current == 0:
            continue
        low_value = current * (1 - spread_pct)
        high_value = current * (1 + spread_pct)
        low_break_even = break_even_customers(_set_driver(drivers, name, low_value), drivers.horizon_months)
        high_break_even = break_even_customers(_set_driver(drivers, name, high_value), drivers.horizon_months)
        if low_break_even is None or high_break_even is None:
            continue
        impact = abs(high_break_even - low_break_even)
        bars.append(TornadoBar(driver=name, low_value=low_break_even, high_value=high_break_even, impact=impact))
    bars.sort(key=lambda bar: bar.impact, reverse=True)
    return bars


# --- internals ---------------------------------------------------------


def _apply_scenario(drivers: EconomicsDrivers, scenario: str) -> EconomicsDrivers:
    multipliers = _SCENARIO_MULTIPLIERS.get(scenario, {})
    if not multipliers:
        return drivers

    updated = drivers.model_copy(deep=True)
    if "monthly_churn_pct" in multipliers and updated.monthly_churn_pct.value is not None:
        updated.monthly_churn_pct.value = min(1.0, updated.monthly_churn_pct.value * multipliers["monthly_churn_pct"])
    if "conversion_pct" in multipliers and updated.ramp.conversion_pct.value is not None:
        original_conversion = updated.ramp.conversion_pct.value
        scaled_conversion = min(1.0, original_conversion * multipliers["conversion_pct"])
        updated.ramp.conversion_pct.value = scaled_conversion
        # The multiplier actually applied, after the 1.0 clamp - not the raw
        # scenario constant - so steady-state stays consistent with whatever
        # conversion value the scenario ended up using.
        effective_multiplier = scaled_conversion / original_conversion if original_conversion else 1.0

        # Steady-state customers is proportional to conversion under both
        # acquisition modes `_customer_cohorts` supports: the fixed-pool mode
        # (steady_state set directly, e.g. addressable_customers x conversion
        # from core/economics_intake.py, with offers_per_month left unset) and
        # the ongoing-funnel mode (offers x conversion computed fresh every
        # month, with steady_state left unset). Scaling the existing value by
        # the same ratio conversion moved handles the fixed-pool mode; the
        # funnel mode needs no action here because it re-derives demand from
        # the now-scaled conversion_pct on every call. The previous version of
        # this function only handled the funnel mode (it required
        # `offers_per_month` to be set), so a form-supplied case - which is
        # exactly the fixed-pool mode - saw its low/high scenarios vary only
        # through churn, not conversion. See AUDIT_FINDINGS.md finding M1.
        if updated.ramp.steady_state_customers.value is not None:
            updated.ramp.steady_state_customers.value *= effective_multiplier
    return updated


def _customer_cohorts(
    ramp: RampProfile,
    churn: SourcedValue,
    months: int,
    warnings: list[str],
) -> list[tuple[float, float, float]]:
    """Month-by-month (new_customers, churned_customers, active_customers).

    Two acquisition modes are supported. If `steady_state_customers` is set,
    the model treats this as a fixed-pool upsell: intake ramps linearly to
    that ceiling over `ramp_months` and stops - there is no larger population
    left to acquire from once the addressable base has been offered the
    upgrade. If instead `offers_per_month` and `conversion_pct` are both set
    with no steady-state ceiling, the model treats this as an ongoing funnel
    that keeps acquiring at a constant rate for the whole horizon. If neither
    is available, the cohort stays empty and a warning is recorded rather than
    guessing a ramp shape with no basis.
    """
    churn_rate = churn.value or 0.0
    ramp_months = int(ramp.ramp_months.value) if ramp.ramp_months.value else None
    steady_state = ramp.steady_state_customers.value
    offers = ramp.offers_per_month.value
    conversion = ramp.conversion_pct.value

    monthly_intake: list[float]
    if steady_state is not None and ramp_months:
        per_month = steady_state / ramp_months
        monthly_intake = [per_month if index < ramp_months else 0.0 for index in range(months)]
    elif offers is not None and conversion is not None:
        constant_intake = offers * conversion
        monthly_intake = [constant_intake for _ in range(months)]
    else:
        warnings.append("No ramp data (steady-state customers or offers x conversion) - cohort is empty.")
        monthly_intake = [0.0 for _ in range(months)]

    cohorts: list[tuple[float, float, float]] = []
    active = 0.0
    for new_customers in monthly_intake:
        churned = active * churn_rate
        active = active - churned + new_customers
        cohorts.append((new_customers, churned, active))
    return cohorts


def _active_demand_drivers(ramp: RampProfile) -> tuple[SourcedValue, ...]:
    """The ramp drivers that actually feed the cohort, mirroring
    `_customer_cohorts`'s own mode selection.

    The two acquisition modes are mutually exclusive, and whichever one is not
    in use structurally never gets a value from the input form - it stays
    `None` with `provenance="assumption"` forever, regardless of how
    well-sourced the rest of the drivers are. Folding that permanently-unset,
    permanently-irrelevant field into `worst_provenance` would mark every
    display figure "illustrative" even when every driver that actually
    matters is management-provided, which is exactly the false-conservatism
    this function exists to avoid.
    """
    if ramp.steady_state_customers.value is not None and ramp.ramp_months.value:
        return (ramp.steady_state_customers, ramp.ramp_months)
    if ramp.offers_per_month.value is not None and ramp.conversion_pct.value is not None:
        return (ramp.offers_per_month, ramp.conversion_pct)
    # Neither mode is resolvable - the cohort is empty and canonical figures
    # derived from it are already None, but report the widest set so any
    # figure that does compute (e.g. contribution_per_customer_year, which
    # does not depend on the cohort) is still labelled conservatively.
    return (ramp.steady_state_customers, ramp.ramp_months, ramp.offers_per_month, ramp.conversion_pct)


def _monthly_revenue(active_customers: float, price: SourcedValue) -> float:
    if price.value is None:
        return 0.0
    return active_customers * price.value


def _monthly_contribution(
    revenue: float,
    margin: SourcedValue,
    variable_cost: SourcedValue,
    active_customers: float,
) -> float:
    if variable_cost.value is not None:
        return revenue - variable_cost.value * active_customers
    if margin.value is not None:
        return revenue * margin.value
    return 0.0


def _cost_schedule(costs: CostProfile, months: int) -> list[tuple[float, float, float]]:
    """Month-by-month (one_off_cost, marketing_cost, fixed_cost). One-off
    investment and marketing spend are each spread evenly over their own
    window rather than landing as a single lump in month one, because cash
    timing - not just the total - is what review issue 2 asked for."""
    one_off_total = costs.one_off_investment.value or 0.0
    one_off_spread = max(1, int(costs.investment_spread_months.value or 1))
    marketing_total = costs.marketing_spend_total.value or 0.0
    marketing_spread = max(1, int(costs.marketing_spread_months.value or 1))
    fixed_cost = costs.monthly_fixed_cost.value or 0.0

    one_off_per_month = one_off_total / one_off_spread
    marketing_per_month = marketing_total / marketing_spread

    schedule: list[tuple[float, float, float]] = []
    for index in range(months):
        month_one_off = one_off_per_month if index < one_off_spread else 0.0
        month_marketing = marketing_per_month if index < marketing_spread else 0.0
        schedule.append((month_one_off, month_marketing, fixed_cost))
    return schedule


def _total_cost_over_horizon(costs: CostProfile, months: int) -> float | None:
    if months <= 0:
        return None
    if all(cost.value is None for cost in (costs.one_off_investment, costs.marketing_spend_total, costs.monthly_fixed_cost)):
        return None  # no cost is known, so a total of zero would be invented, not computed
    one_off = costs.one_off_investment.value or 0.0
    marketing = costs.marketing_spend_total.value or 0.0
    fixed = (costs.monthly_fixed_cost.value or 0.0) * months
    return one_off + marketing + fixed


def _payback_month(lines: list[MonthlyLine]) -> int | None:
    for line in lines:
        if line.cumulative_cash >= 0:
            return line.month
    return None


def _peak_funding_need(lines: list[MonthlyLine]) -> float:
    lowest = min((line.cumulative_cash for line in lines), default=0.0)
    return -lowest if lowest < 0 else 0.0


def _contribution_per_customer_year(
    price: SourcedValue,
    margin: SourcedValue,
    variable_cost: SourcedValue,
) -> float | None:
    if price.value is None:
        return None
    if variable_cost.value is not None:
        return (price.value - variable_cost.value) * 12
    if margin.value is not None:
        return price.value * 12 * margin.value
    return None


def _price_basis_note(drivers: EconomicsDrivers) -> str:
    price = drivers.price_per_customer_month
    baseline = drivers.baseline_price_per_month
    currency = drivers.currency

    if drivers.revenue_basis == "incremental_upgrade" and price.value is not None and baseline.value is not None:
        new_price = baseline.value + price.value
        return (
            f"Incremental upgrade: {new_price:,.0f} - {baseline.value:,.0f} = "
            f"{price.value:,.0f} {currency}/month."
        )
    if price.value is not None:
        return f"New-customer price: {price.value:,.0f} {currency}/month."
    return "Price is not yet set."


def _display_figures(drivers: EconomicsDrivers, canonical: dict[str, float]) -> dict[str, str]:
    # Every driver build_financial_model actually reads for this drivers
    # object's own acquisition mode, not just the five price/margin/cost
    # fields that happened to be listed here before. The demand-side drivers
    # (churn, addressable customers, and whichever of the two mutually
    # exclusive ramp modes is active) determine every line's active_customers
    # just as much as price and cost do - omitting them let a figure whose
    # entire demand curve was model-assumed print without the "illustrative"
    # label. See AUDIT_FINDINGS.md finding M2.
    provenance = worst_provenance(
        drivers.price_per_customer_month,
        drivers.gross_margin_pct,
        drivers.monthly_churn_pct,
        drivers.addressable_customers,
        drivers.costs.one_off_investment,
        drivers.costs.investment_spread_months,
        drivers.costs.monthly_fixed_cost,
        drivers.costs.marketing_spend_total,
        drivers.costs.marketing_spread_months,
        drivers.costs.variable_cost_per_customer_month,
        drivers.costs.budget_ceiling,
        *_active_demand_drivers(drivers.ramp),
    )
    display: dict[str, str] = {}
    for name, value in canonical.items():
        is_ratio = name == "required_penetration_pct"
        sourced = SourcedValue(value=value, unit="", provenance=provenance)
        display[name] = format_sourced(sourced, is_ratio=is_ratio)
    return display


def _get_driver(drivers: EconomicsDrivers, dotted_name: str) -> float | None:
    return _get_sourced(drivers, dotted_name).value


def _get_sourced(drivers: EconomicsDrivers, dotted_name: str) -> SourcedValue:
    if "." in dotted_name:
        group, field = dotted_name.split(".", 1)
        return getattr(getattr(drivers, group), field)
    return getattr(drivers, dotted_name)


def _set_driver(drivers: EconomicsDrivers, dotted_name: str, value: float) -> EconomicsDrivers:
    updated = drivers.model_copy(deep=True)
    if "." in dotted_name:
        group, field = dotted_name.split(".", 1)
        getattr(getattr(updated, group), field).value = value
    else:
        getattr(updated, dotted_name).value = value
    return updated
