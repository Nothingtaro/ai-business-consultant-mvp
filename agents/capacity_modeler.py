"""Support capacity modeling agent (ENHANCEMENT_PLAN.md Phase 2).

Fixes review issue 7: capacity was modeled as a naive ticket-buffer divided by
one ticket per customer, with no handle time, escalation, repeat-contact, or
onboarding-spike accounting. As with `agents/financial_analyst.py`, the model
proposes drivers only - `core/capacity_model.py` computes every ceiling,
safety margin, and wave plan.
"""

from __future__ import annotations

from core.capacity_model import (
    build_capacity_model,
    capacity_drivers_to_markdown,
    missing_capacity_driver_names,
    normalise_capacity_drivers,
)
from core.config import AppConfig
from core.provenance import SourcedValue
from core.schemas import AgentResult, BusinessProblemInput, CapacityDriverDraft, CapacityDrivers, CapacityModel
from utils.llm_client import AgentUsage, call_agent
from utils.prompt_loader import load_prompt_template, load_system_prompt, render_prompt


def run(
    business_input: BusinessProblemInput,
    prior_results: list[AgentResult],
    config: AppConfig,
) -> tuple[AgentResult, AgentUsage]:
    system_prompt = load_system_prompt(config)
    template = load_prompt_template(config.prompts_dir, "capacity_model")
    context, template_instructions = render_prompt(template, business_input, prior_results)

    drivers = normalise_capacity_drivers(business_input.economics)
    missing = missing_capacity_driver_names(drivers)
    instructions = _augment_instructions(template_instructions, drivers, missing)

    draft, usage = call_agent(system_prompt, context, instructions, CapacityDriverDraft, config=config)

    merged = _merge_draft(drivers, draft)
    model = build_capacity_model(merged)

    result = AgentResult(
        key="capacity_model",
        title="Support Capacity Model",
        content=_context_markdown(model) + "\n\n" + capacity_drivers_to_markdown(merged),
        data=model.model_dump(),
    )
    return result, usage


def _context_markdown(model: CapacityModel) -> str:
    """What downstream agents read: the ceilings and the wave-plan shape, not
    every individual wave's row at full precision. See AUDIT_FINDINGS.md
    finding H5 - the same curation `agents/financial_analyst.py` applies to
    its much larger scenario output, kept here for consistency even though
    this model's own JSON dump is small."""
    lines = ["## Support Capacity Model"]

    def _fmt(value: float | None, suffix: str = "") -> str:
        return f"{value:,.1f}{suffix}" if value is not None else "Not computed"

    lines.append(f"- Effective tickets / customer / month (steady state): {_fmt(model.effective_tickets_per_customer_month)}")
    lines.append(f"- Effective tickets / customer / month (onboarding): {_fmt(model.effective_tickets_per_customer_month_onboarding)}")
    lines.append(f"- Safe monthly ticket capacity: {_fmt(model.safe_monthly_ticket_capacity)}")
    lines.append(f"- Max supportable customers (steady state): {_fmt(model.max_supportable_customers_steady_state)}")
    lines.append(f"- Max supportable customers (during onboarding): {_fmt(model.max_supportable_customers_during_onboarding)}")
    lines.append(f"- Naive 90%-of-buffer stop trigger: {_fmt(model.stop_trigger_customers)} customers")
    utilisation_pct = (
        model.utilisation_at_stop_trigger_pct * 100 if model.utilisation_at_stop_trigger_pct is not None else None
    )
    lines.append(f"- Real utilisation at that stop trigger: {_fmt(utilisation_pct, '%')}")
    if model.waves:
        final_wave = model.waves[-1]
        unsafe_waves = sum(1 for wave in model.waves if not wave.safe)
        lines.append(
            f"- Wave plan: {len(model.waves)} wave(s) over {final_wave.month} month(s), reaching "
            f"{final_wave.cumulative_customers:,.0f} customers"
            + (f" ({unsafe_waves} wave(s) flagged unsafe)" if unsafe_waves else "")
        )
    if model.warnings:
        lines.append(f"- Warnings: {'; '.join(model.warnings)}")
    return "\n".join(lines)


def _augment_instructions(template_instructions: str, drivers: CapacityDrivers, missing: list[str]) -> str:
    missing_block = "\n".join(f"- {name}" for name in missing) or "(nothing - every driver is already locked.)"
    return (
        f"{template_instructions}\n\n"
        f"{capacity_drivers_to_markdown(drivers)}\n\n"
        "### Drivers still needed\n\n"
        f"{missing_block}"
    )


def _merge_draft(drivers: CapacityDrivers, draft: CapacityDriverDraft) -> CapacityDrivers:
    merged = drivers.model_copy(deep=True)
    merged.monthly_ticket_buffer = _fill(merged.monthly_ticket_buffer, draft.monthly_ticket_buffer)
    merged.tickets_per_customer_month = _fill(merged.tickets_per_customer_month, draft.tickets_per_customer_month)
    merged.avg_handle_time_minutes = _fill(merged.avg_handle_time_minutes, draft.avg_handle_time_minutes)
    merged.escalation_rate_pct = _fill(merged.escalation_rate_pct, draft.escalation_rate_pct)
    merged.escalation_handle_time_minutes = _fill(
        merged.escalation_handle_time_minutes, draft.escalation_handle_time_minutes
    )
    merged.repeat_contact_factor = _fill(merged.repeat_contact_factor, draft.repeat_contact_factor)
    merged.onboarding_spike_multiplier = _fill(
        merged.onboarding_spike_multiplier, draft.onboarding_spike_multiplier
    )
    merged.onboarding_months = _fill(merged.onboarding_months, draft.onboarding_months)
    # target_utilisation_pct is deliberately never filled from the draft: the
    # prompt already tells the model to propose 0.75-0.90, but the safety
    # margin is exactly the number review issue 7 flagged as pushed too high
    # (a 90%-of-buffer trigger implying ~99% real utilisation), so it defaults
    # to core/capacity_model.py's own 85% floor unless a human sets it.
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
