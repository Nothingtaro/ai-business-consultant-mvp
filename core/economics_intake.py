"""Turn optional form-level economics into locked, provenance-tagged drivers.

Every value the user actually typed into the form is locked as
`management_provided` here and is never overwritten downstream - not by the
financial-drivers agent, not by the financial engine. Blanks stay `None` so
`missing_driver_names` can tell `agents/financial_analyst.py` exactly which
fields it is allowed to propose, and nothing else.
"""

from __future__ import annotations

import re

from core.provenance import SourcedValue
from core.schemas import CostProfile, EconomicsDrivers, EconomicsInput, RampProfile


# The currency a brief writes its money in, when the economics form was left
# blank. Checked in order; the first that appears wins. THB, the product's home
# market, stays the default for a brief that names none.
_CURRENCY_MARKERS: tuple[tuple[str, str], ...] = (
    ("THB", r"\bTHB\b|\bbaht\b|บาท|฿"),
    ("USD", r"US\$|\bUSD\b|\$\s?\d"),
    ("EUR", r"€|\bEUR\b|\beuros?\b"),
    ("GBP", r"£|\bGBP\b"),
    ("SGD", r"S\$|\bSGD\b"),
    ("JPY", r"¥|\bJPY\b|\byen\b"),
)


def brief_currency(text: str) -> str | None:
    """The currency the brief's own figures are in, or None when it names none.
    The earliest mention wins, so 'US$13.8bn of debts' in a brief that later
    mentions baht is read as US dollars."""
    found = [(match.start(), code) for code, pattern in _CURRENCY_MARKERS
             if (match := re.search(pattern, text, flags=re.IGNORECASE))]
    return min(found)[1] if found else None


def normalise_economics(economics: EconomicsInput | None) -> EconomicsDrivers:
    """Lock every user-supplied field as `management_provided`; leave the rest
    `None` with `provenance="assumption"` as a placeholder for the agent to
    fill. The agent step is expected to replace, never merge into, a driver
    whose provenance is already `management_provided`."""
    source = economics or EconomicsInput()

    incremental_price = source.incremental_price_per_month
    conversion_ratio = _as_ratio(source.expected_conversion_pct)
    steady_state_customers = (
        source.addressable_customers * conversion_ratio
        if source.addressable_customers is not None and conversion_ratio is not None
        else None
    )

    return EconomicsDrivers(
        currency=source.currency,
        revenue_basis=source.revenue_basis,
        horizon_months=source.horizon_months,
        price_per_customer_month=_sourced(
            incremental_price,
            f"{source.currency}/month",
            "Incremental upgrade price (new − baseline)."
            if source.revenue_basis == "incremental_upgrade"
            else "New-customer price.",
        ),
        baseline_price_per_month=_sourced(
            source.baseline_price_per_month,
            f"{source.currency}/month",
            "Price the customer already pays, before any upgrade.",
        ),
        addressable_customers=_sourced(
            float(source.addressable_customers) if source.addressable_customers is not None else None,
            "customers",
            "Total customers eligible for this offer.",
        ),
        gross_margin_pct=_sourced(
            _as_ratio(source.gross_margin_pct),
            "%",
            "Gross margin on the incremental or new revenue.",
        ),
        monthly_churn_pct=_sourced(
            _as_ratio(source.monthly_churn_pct),
            "%/month",
            "Monthly churn rate of active customers.",
        ),
        ramp=RampProfile(
            ramp_months=_sourced(
                float(source.ramp_months) if source.ramp_months is not None else None,
                "months",
                "Months to reach steady-state adoption.",
            ),
            conversion_pct=_sourced(
                conversion_ratio,
                "%",
                "Expected conversion rate from offer to paying customer.",
            ),
            offers_per_month=_sourced(None, "offers/month", "Not supplied on the form."),
            steady_state_customers=(
                SourcedValue(
                    value=steady_state_customers,
                    unit="customers",
                    provenance="computed",
                    source_note="addressable_customers x expected_conversion_pct.",
                )
                if steady_state_customers is not None
                else _sourced(None, "customers", "Not supplied on the form; needs addressable_customers and expected_conversion_pct.")
            ),
        ),
        costs=CostProfile(
            one_off_investment=_sourced(
                source.one_off_investment, source.currency, "One-time build/launch cost."
            ),
            investment_spread_months=_sourced(None, "months", "Not supplied on the form."),
            monthly_fixed_cost=_sourced(
                source.monthly_fixed_cost, f"{source.currency}/month", "Recurring fixed operating cost."
            ),
            marketing_spend_total=_sourced(
                source.marketing_spend_total, source.currency, "Total marketing spend over the horizon."
            ),
            marketing_spread_months=_sourced(None, "months", "Not supplied on the form."),
            variable_cost_per_customer_month=_sourced(None, f"{source.currency}/month", "Not supplied on the form."),
            budget_ceiling=_sourced(source.budget_ceiling, source.currency, "Maximum approved spend."),
        ),
        notes=[],
    )


def missing_driver_names(drivers: EconomicsDrivers) -> list[str]:
    """Names of every driver still unresolved (value is None), in the same
    dotted form the financial-drivers prompt uses to ask for them."""
    missing: list[str] = []
    _check(missing, "price_per_customer_month", drivers.price_per_customer_month)
    _check(missing, "baseline_price_per_month", drivers.baseline_price_per_month)
    _check(missing, "addressable_customers", drivers.addressable_customers)
    _check(missing, "gross_margin_pct", drivers.gross_margin_pct)
    _check(missing, "monthly_churn_pct", drivers.monthly_churn_pct)
    _check(missing, "ramp.ramp_months", drivers.ramp.ramp_months)
    _check(missing, "ramp.conversion_pct", drivers.ramp.conversion_pct)
    _check(missing, "ramp.offers_per_month", drivers.ramp.offers_per_month)
    _check(missing, "ramp.steady_state_customers", drivers.ramp.steady_state_customers)
    _check(missing, "costs.one_off_investment", drivers.costs.one_off_investment)
    _check(missing, "costs.investment_spread_months", drivers.costs.investment_spread_months)
    _check(missing, "costs.monthly_fixed_cost", drivers.costs.monthly_fixed_cost)
    _check(missing, "costs.marketing_spend_total", drivers.costs.marketing_spend_total)
    _check(missing, "costs.marketing_spread_months", drivers.costs.marketing_spread_months)
    _check(missing, "costs.variable_cost_per_customer_month", drivers.costs.variable_cost_per_customer_month)
    _check(missing, "costs.budget_ceiling", drivers.costs.budget_ceiling)
    return missing


def drivers_to_markdown(drivers: EconomicsDrivers) -> str:
    """Rendered into agent context so every downstream step reads the same
    locked drivers rather than re-deriving them from prose."""
    lines = [
        "## Economics Drivers",
        "",
        f"**Currency:** {drivers.currency}",
        f"**Revenue basis:** {drivers.revenue_basis}",
        f"**Horizon:** {drivers.horizon_months} months",
        "",
        "| Driver | Value | Unit | Provenance | Note |",
        "| --- | --- | --- | --- | --- |",
    ]
    named = [
        ("Price per customer / month", drivers.price_per_customer_month),
        ("Baseline price / month", drivers.baseline_price_per_month),
        ("Addressable customers", drivers.addressable_customers),
        ("Gross margin %", drivers.gross_margin_pct),
        ("Monthly churn %", drivers.monthly_churn_pct),
        ("Ramp months", drivers.ramp.ramp_months),
        ("Conversion %", drivers.ramp.conversion_pct),
        ("Offers / month", drivers.ramp.offers_per_month),
        ("Steady-state customers", drivers.ramp.steady_state_customers),
        ("One-off investment", drivers.costs.one_off_investment),
        ("Investment spread (months)", drivers.costs.investment_spread_months),
        ("Monthly fixed cost", drivers.costs.monthly_fixed_cost),
        ("Marketing spend total", drivers.costs.marketing_spend_total),
        ("Marketing spread (months)", drivers.costs.marketing_spread_months),
        ("Variable cost / customer / month", drivers.costs.variable_cost_per_customer_month),
        ("Budget ceiling", drivers.costs.budget_ceiling),
    ]
    for label, sourced in named:
        value_text = "Not set" if sourced.value is None else f"{sourced.value:g}"
        lines.append(f"| {label} | {value_text} | {sourced.unit} | {sourced.provenance} | {sourced.source_note} |")
    if drivers.notes:
        lines.append("")
        lines.append("**Notes:** " + "; ".join(drivers.notes))
    return "\n".join(lines)


def _sourced(value: float | None, unit: str, note: str) -> SourcedValue:
    return SourcedValue(
        value=value,
        unit=unit,
        provenance="management_provided" if value is not None else "assumption",
        source_note=note,
    )


def _as_ratio(percentage: float | None) -> float | None:
    """Form fields collect a percentage as a human number (e.g. 82 for 82%);
    the engine works in ratios (0.82)."""
    if percentage is None:
        return None
    return percentage / 100.0


def _check(missing: list[str], name: str, sourced: SourcedValue) -> None:
    if sourced.value is None:
        missing.append(name)
