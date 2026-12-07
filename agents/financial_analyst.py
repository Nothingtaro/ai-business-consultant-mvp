"""The one agent whose numbers never come from the model.

ENHANCEMENT_PLAN.md Phase 1: this agent asks the LLM for drivers only
(`FinancialDriverDraft`) and never for revenue, margin, break-even, or cash
flow. Everything derived is computed by `core/financial_engine.py`. Whatever
the user already supplied on the input form was locked as
`management_provided` by `core/economics_intake.py` before this agent ever
runs, and this agent is only allowed to fill what is still blank.

This is the fix for review issue 1 (wrong revenue baseline), issue 2 (an
18-month conclusion drawn from a 12-month model), and issue 3 (numbers that
disagree across sections): none of those are prompt-wording problems, and no
amount of asking the model to "double check its arithmetic" fixes them. Moving
the arithmetic out of the model is what fixes them.
"""

from __future__ import annotations

from core.config import AppConfig
from core.economics_intake import brief_currency, drivers_to_markdown, missing_driver_names, normalise_economics
from core.financial_engine import build_scenario_set
from core.provenance import SourcedValue, format_sourced
from core.schemas import (
    AgentResult,
    BreakEvenLogic,
    BusinessProblemInput,
    EconomicsDrivers,
    EconomicsInput,
    FinancialAssumptionItem,
    FinancialAssumptionOutput,
    FinancialDriverAssumption,
    FinancialDriverDraft,
    FinancialScenario,
    KPIDriverItem,
    ScenarioSet,
)
from utils.json_parser import model_to_markdown
from utils.llm_client import AgentUsage, call_agent
from utils.prompt_loader import load_prompt_template, load_system_prompt, render_prompt

# Presentational spread only, used for the assumptions/driver-assumptions
# tables the report and UI already render. It is not the scenario logic - the
# authoritative low/base/high figures live in `financial_model`, computed by
# `core/financial_engine.py::build_scenario_set`.
_PRESENTATION_SPREAD = 0.2

_KEY_DRIVERS: tuple[tuple[str, str, str], ...] = (
    ("Incremental price per customer per month", "Pricing", "price_per_customer_month"),
    ("Gross margin", "Margin", "gross_margin_pct"),
    ("Monthly churn", "Volume", "monthly_churn_pct"),
    ("Conversion rate (offer to paying customer)", "Volume", "ramp.conversion_pct"),
    ("Addressable customers", "Volume", "addressable_customers"),
)


def run(
    business_input: BusinessProblemInput,
    prior_results: list[AgentResult],
    config: AppConfig,
) -> tuple[AgentResult, AgentUsage]:
    system_prompt = load_system_prompt(config)
    template = load_prompt_template(config.prompts_dir, "financial_assumptions")
    context, template_instructions = render_prompt(template, business_input, prior_results)

    economics = business_input.economics
    if economics is None:  # no form: the money is in whatever currency the brief writes it in
        currency = brief_currency(" ".join((business_input.budget, business_input.problem, business_input.constraints)))
        economics = EconomicsInput(currency=currency) if currency else None
    drivers = normalise_economics(economics)
    missing = missing_driver_names(drivers)
    instructions = _augment_instructions(template_instructions, drivers, missing)

    draft, usage = call_agent(system_prompt, context, instructions, FinancialDriverDraft, config=config)

    merged = _merge_draft(drivers, draft)
    scenario_set = build_scenario_set(merged)
    output = _build_output(merged, scenario_set, draft)

    result = AgentResult(
        key="financial_assumptions",
        title="Financial Assumption Table",
        content=_context_markdown(output) + "\n\n" + drivers_to_markdown(merged),
        data=output.model_dump(),
    )
    return result, usage


def _context_markdown(output: FinancialAssumptionOutput) -> str:
    """What every downstream agent actually reads for this step - not the raw
    JSON dump of all three scenarios' full 18-month cohort models.

    `financial_model` alone runs to roughly 25,000 characters (~6,000 tokens):
    3 scenarios x 18 `MonthlyLine` objects at full float precision, with none
    of the reduced-precision discipline `display_figures` already applies.
    Every one of the ~6 agents that run after this one paid for that in full,
    every run, and nothing stopped a later agent from quoting a raw monthly
    figure instead of the rounded, provenance-labelled one. See
    AUDIT_FINDINGS.md finding H5. Full precision is untouched in `data` for
    the UI, the exporters, and any future numeric-audit gate - only the
    prompt-facing text is curated.
    """
    shell = output.model_copy(update={"financial_model": None})
    parts = [model_to_markdown(shell)]
    if output.financial_model:
        parts.append(_scenario_set_summary_markdown(output.financial_model))
    return "\n\n".join(parts)


def _scenario_set_summary_markdown(scenario_set: ScenarioSet) -> str:
    lines = ["## Financial Model - Scenario Summary", "", "(Full monthly detail is available in the app's Financials tab, not repeated here.)"]
    for model in (scenario_set.low, scenario_set.base, scenario_set.high):
        lines.append(f"\n### {model.scenario.title()} case")
        lines.append(model.price_basis_note)
        for figure_name, display_text in model.display_figures.items():
            lines.append(f"- {figure_name}: {display_text}")
        payback = (f"month {model.payback_month}" if model.payback_month
                   else "not reached within the horizon" if model.lines else "not computed (no price, so no revenue)")
        lines.append(f"- Payback: {payback}")
        if model.within_budget is not None:
            lines.append(f"- Within stated budget ceiling: {'yes' if model.within_budget else 'no'}")
        if model.warnings:
            lines.append(f"- Warnings: {'; '.join(model.warnings)}")
    if scenario_set.tornado:
        lines.append("\n### Sensitivity (top drivers by impact on break-even customers)")
        for bar in scenario_set.tornado[:5]:
            if bar.low_value is None or bar.high_value is None:
                continue
            lines.append(f"- {bar.driver}: {bar.low_value:,.0f} to {bar.high_value:,.0f} (impact {bar.impact:,.0f})")
    return "\n".join(lines)


def _augment_instructions(template_instructions: str, drivers: EconomicsDrivers, missing: list[str]) -> str:
    """Appended after the cache breakpoint (see utils/prompt_loader.py), so it
    never invalidates the shared prefix every other agent reads from."""
    missing_block = "\n".join(f"- {name}" for name in missing) or "(nothing - every driver is already locked.)"
    return (
        f"{template_instructions}\n\n"
        f"{drivers_to_markdown(drivers)}\n\n"
        "### Drivers still needed\n\n"
        f"{missing_block}"
    )


def _merge_draft(drivers: EconomicsDrivers, draft: FinancialDriverDraft) -> EconomicsDrivers:
    """Fill only the drivers that were still blank. A driver already carrying
    a value - `management_provided` or `computed` - is never overwritten,
    regardless of what the draft proposes for it."""
    merged = drivers.model_copy(deep=True)
    merged.price_per_customer_month = _fill(merged.price_per_customer_month, draft.price_per_customer_month)
    merged.baseline_price_per_month = _fill(merged.baseline_price_per_month, draft.baseline_price_per_month)
    merged.addressable_customers = _fill(merged.addressable_customers, draft.addressable_customers)
    merged.gross_margin_pct = _fill(merged.gross_margin_pct, draft.gross_margin_pct)
    merged.monthly_churn_pct = _fill(merged.monthly_churn_pct, draft.monthly_churn_pct)

    merged.ramp.ramp_months = _fill(merged.ramp.ramp_months, draft.ramp.ramp_months)
    merged.ramp.conversion_pct = _fill(merged.ramp.conversion_pct, draft.ramp.conversion_pct)
    merged.ramp.offers_per_month = _fill(merged.ramp.offers_per_month, draft.ramp.offers_per_month)
    merged.ramp.steady_state_customers = _fill(merged.ramp.steady_state_customers, draft.ramp.steady_state_customers)

    merged.costs.one_off_investment = _fill(merged.costs.one_off_investment, draft.costs.one_off_investment)
    merged.costs.investment_spread_months = _fill(
        merged.costs.investment_spread_months, draft.costs.investment_spread_months
    )
    merged.costs.monthly_fixed_cost = _fill(merged.costs.monthly_fixed_cost, draft.costs.monthly_fixed_cost)
    merged.costs.marketing_spend_total = _fill(merged.costs.marketing_spend_total, draft.costs.marketing_spend_total)
    merged.costs.marketing_spread_months = _fill(
        merged.costs.marketing_spread_months, draft.costs.marketing_spread_months
    )
    merged.costs.variable_cost_per_customer_month = _fill(
        merged.costs.variable_cost_per_customer_month, draft.costs.variable_cost_per_customer_month
    )
    merged.costs.budget_ceiling = _fill(merged.costs.budget_ceiling, draft.costs.budget_ceiling)

    merged.notes = list(draft.rationale) + [f"Validation needed: {item}" for item in draft.validation_sources]
    return merged


def _fill(sourced: SourcedValue, draft_value: float | None) -> SourcedValue:
    if sourced.value is not None:
        return sourced
    if draft_value is None:
        return sourced
    return SourcedValue(
        value=draft_value,
        unit=sourced.unit,
        provenance="assumption",
        source_note=sourced.source_note,
        confidence="low",
    )


def _build_output(
    merged: EconomicsDrivers,
    scenario_set: ScenarioSet,
    draft: FinancialDriverDraft,
) -> FinancialAssumptionOutput:
    base = scenario_set.base
    validation_sources = draft.validation_sources or [
        "Uploaded finance, billing, or CRM data.",
        "Support ticketing system history.",
        "Sales or growth team's own conversion tracking.",
    ]

    return FinancialAssumptionOutput(
        assumptions=_build_assumptions(merged, validation_sources),
        kpi_driver_tree=_build_kpi_driver_tree(base, merged),
        driver_assumptions=_build_driver_assumptions(merged, validation_sources),
        scenarios=_build_scenarios(scenario_set),
        break_even_logic=_build_break_even_logic(base, merged),
        simple_financial_logic=_build_simple_financial_logic(base),
        sensitivities=_build_sensitivities(scenario_set),
        financial_model=scenario_set,
    )


def _get_sourced(drivers: EconomicsDrivers, dotted_name: str) -> SourcedValue:
    if "." in dotted_name:
        group, field = dotted_name.split(".", 1)
        return getattr(getattr(drivers, group), field)
    return getattr(drivers, dotted_name)


def _low_high(value: float | None) -> tuple[float | None, float | None]:
    if value is None:
        return None, None
    return value * (1 - _PRESENTATION_SPREAD), value * (1 + _PRESENTATION_SPREAD)


def _build_assumptions(drivers: EconomicsDrivers, validation_sources: list[str]) -> list[FinancialAssumptionItem]:
    items: list[FinancialAssumptionItem] = []
    for label, _category, dotted_name in _KEY_DRIVERS:
        sourced = _get_sourced(drivers, dotted_name)
        is_ratio = dotted_name.endswith("_pct")
        low, high = _low_high(sourced.value)
        items.append(
            FinancialAssumptionItem(
                assumption=label,
                base_case_value=format_sourced(sourced, is_ratio=is_ratio),
                low_case=format_sourced(_with_value(sourced, low), is_ratio=is_ratio),
                high_case=format_sourced(_with_value(sourced, high), is_ratio=is_ratio),
                rationale=sourced.source_note or "See drivers table.",
                validation_source=validation_sources[0] if validation_sources else "Requires validation.",
            )
        )
    return items


def _build_driver_assumptions(
    drivers: EconomicsDrivers, validation_sources: list[str]
) -> list[FinancialDriverAssumption]:
    items: list[FinancialDriverAssumption] = []
    for label, category, dotted_name in _KEY_DRIVERS:
        sourced = _get_sourced(drivers, dotted_name)
        is_ratio = dotted_name.endswith("_pct")
        low, high = _low_high(sourced.value)
        items.append(
            FinancialDriverAssumption(
                driver=label,
                category=category,
                base_case_value=format_sourced(sourced, is_ratio=is_ratio),
                worst_case_value=format_sourced(_with_value(sourced, low), is_ratio=is_ratio),
                best_case_value=format_sourced(_with_value(sourced, high), is_ratio=is_ratio),
                rationale=sourced.source_note or "See drivers table.",
                validation_source=validation_sources[0] if validation_sources else "Requires validation.",
            )
        )
    return items


def _with_value(sourced: SourcedValue, value: float | None) -> SourcedValue:
    return sourced.model_copy(update={"value": value})


def _build_kpi_driver_tree(base, drivers: EconomicsDrivers) -> list[KPIDriverItem]:
    return [
        KPIDriverItem(
            kpi="Break-even customers",
            driver="Price, gross margin, and total cost over the horizon",
            formula_or_logic="total cost over horizon / (price x gross margin x horizon months)",
            data_needed="Uploaded cost actuals and confirmed pricing.",
            assumption_if_no_data=(
                base.display_figures.get("break_even_customers", "Not computed - price or cost is missing.")
            ),
        ),
        KPIDriverItem(
            kpi="Required penetration of addressable segment",
            driver="Break-even customers vs. addressable customers",
            formula_or_logic="break-even customers / addressable customers",
            data_needed="Confirmed addressable segment size.",
            assumption_if_no_data=base.display_figures.get("required_penetration_pct", "Not computed."),
        ),
        KPIDriverItem(
            kpi="Payback month",
            driver="Monthly cumulative cash across the cohort model",
            formula_or_logic="first month where cumulative cash >= 0",
            data_needed="Confirmed cost timing (investment and marketing spread).",
            assumption_if_no_data=(str(base.payback_month) if base.payback_month
                                   else "Not reached in horizon." if base.lines else "Not computed: no price."),
        ),
        KPIDriverItem(
            kpi="Cumulative cash at horizon",
            driver="Monthly contribution less monthly cost, summed over the horizon",
            formula_or_logic="sum of monthly net cash across the model horizon",
            data_needed="Confirmed fixed cost and marketing spend.",
            assumption_if_no_data=base.display_figures.get("cumulative_cash_at_horizon", "Not computed."),
        ),
    ]


def _build_scenarios(scenario_set: ScenarioSet) -> list[FinancialScenario]:
    scenarios = []
    for model in (scenario_set.low, scenario_set.base, scenario_set.high):
        last_line = model.lines[-1] if model.lines else None
        volume = last_line.active_customers if last_line else None
        revenue = last_line.revenue if last_line else None
        gross_profit = last_line.contribution if last_line else None
        scenarios.append(
            FinancialScenario(
                scenario=model.scenario.title() + " case",
                price=model.price_used_per_month,
                volume=volume,
                variable_cost_per_unit=None,
                fixed_cost=None,
                revenue=revenue,
                variable_cost=None,
                gross_profit=gross_profit,
                gross_margin=None,
                contribution_margin_per_unit=None,
                break_even_units=model.break_even_customers,
                operating_profit=model.cumulative_cash_at_horizon,
                notes=(
                    f"Month {model.horizon_months} snapshot of the full monthly cohort model. "
                    f"{model.price_basis_note}"
                ),
            )
        )
    return scenarios


def _build_break_even_logic(base, drivers: EconomicsDrivers) -> BreakEvenLogic:
    budget_line = "Budget ceiling not supplied."
    if base.budget_headroom is not None:
        status = "within" if base.within_budget else "over"
        budget_line = f"Base-case total cost is {status} the stated budget ceiling ({base.budget_headroom:,.0f} headroom)."
    return BreakEvenLogic(
        formula=(
            "(one_off_investment + monthly_fixed_cost x horizon_months + marketing_spend_total) / "
            "(price_per_customer_month x gross_margin_pct x horizon_months)"
        ),
        interpretation=(
            f"{base.price_basis_note} At the base case, break-even requires approximately "
            f"{base.display_figures.get('break_even_customers', 'an unresolved number of')} customers, "
            f"which is {base.display_figures.get('required_penetration_pct', 'an unresolved share')} "
            "of the addressable segment."
        ),
        key_constraint=budget_line,
    )


def _build_simple_financial_logic(base) -> list[str]:
    lines = [
        base.price_basis_note,
        "Revenue is active customers x price per customer per month, computed monthly over the full horizon - "
        "not a single-period figure multiplied out.",
        "Break-even customers = total cost over the horizon / (price x gross margin x horizon months).",
    ]
    if base.payback_month:
        lines.append(f"Base case reaches cumulative cash payback in month {base.payback_month}.")
    elif base.lines:
        lines.append("Base case does not reach cumulative cash payback within the modeled horizon.")
    else:
        lines.append("Payback and cash are not computed: no price was supplied or proposed, so there is no revenue.")
    return lines


def _build_sensitivities(scenario_set: ScenarioSet) -> list[str]:
    lines = []
    for bar in scenario_set.tornado[:5]:
        if bar.low_value is None or bar.high_value is None:
            continue
        lines.append(
            f"{bar.driver}: break-even customers range from {bar.low_value:,.0f} to {bar.high_value:,.0f} "
            f"when this driver moves +/-20% (impact {bar.impact:,.0f} customers)."
        )
    return lines or ["Not enough resolved drivers to compute a sensitivity range."]
