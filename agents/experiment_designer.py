"""Pilot design agent (ENHANCEMENT_PLAN.md Phase 2).

Fixes review issues 4 and 5: an inconsistent offers/conversion/target
triangle, and a multi-price test with too few offers to read anything
reliably. The model proposes two intents (a commercial smoke test and a
controlled product beta); `core/experiment_design.py` computes sample size,
power, and feasibility, and can reject either intent outright rather than
letting an inconsistent design reach the report.
"""

from __future__ import annotations

from core.config import AppConfig
from core.experiment_design import design_commercial_smoke_test, design_product_beta
from core.schemas import (
    AgentResult,
    BusinessProblemInput,
    CapacityModel,
    EconomicsInput,
    ExperimentDesignerDraft,
    ExperimentDesignOutput,
    ExperimentIntent,
)
from utils.json_parser import model_to_markdown
from utils.llm_client import AgentUsage, call_agent
from utils.prompt_loader import load_prompt_template, load_system_prompt, render_prompt


def run(
    business_input: BusinessProblemInput,
    prior_results: list[AgentResult],
    config: AppConfig,
) -> tuple[AgentResult, AgentUsage]:
    system_prompt = load_system_prompt(config)
    template = load_prompt_template(config.prompts_dir, "experiment_design")
    context, instructions = render_prompt(template, business_input, prior_results)

    draft, usage = call_agent(system_prompt, context, instructions, ExperimentDesignerDraft, config=config)
    smoke_intent, smoke_notes = as_fraction(draft.smoke_test)
    beta_intent, beta_notes = as_fraction(draft.beta_test)

    stat_params = _stat_param_overrides(business_input.economics)
    capacity = _find_capacity_model(prior_results)
    smoke_design = design_commercial_smoke_test(smoke_intent, **stat_params)
    beta_design = (
        design_product_beta(beta_intent, capacity, **stat_params)
        if capacity is not None
        else design_commercial_smoke_test(beta_intent, **stat_params)
    )
    smoke_design.notes.extend(smoke_notes)
    beta_design.notes.extend(beta_notes)

    output = ExperimentDesignOutput(smoke_test=smoke_design, beta_test=beta_design)
    result = AgentResult(
        key="experiment_design",
        title="Pilot Design",
        content=model_to_markdown(output),
        data=output.model_dump(),
    )
    return result, usage


def _stat_param_overrides(economics: EconomicsInput | None) -> dict[str, float]:
    """Only pass the kwargs the user actually set, so an unset field falls
    through to `core/experiment_design.py`'s own default parameter values
    rather than this agent having to duplicate them. See AUDIT_FINDINGS.md
    finding M5."""
    if economics is None:
        return {}
    overrides = {
        "alpha": economics.experiment_alpha,
        "power": economics.experiment_power,
        "mde_pp": economics.experiment_mde_pp,
    }
    return {name: value for name, value in overrides.items() if value is not None}


def _rate_as_fraction(value: float | None) -> float | None:
    """The engine reads conversion as a fraction (0.03 = 3%). A model asked
    for `expected_conversion_pct` often answers 3 for 3%; the engine then
    clamped that to 0.999 and reported 3,996 buyers from 4,000 offers (every
    Haiku full run in examples/eval_baselines/ before this fix). A rate of 1
    or more is read as a percentage; 100% conversion is not a plausible plan."""
    if value is None or value < 1:
        return value
    return value / 100


def as_fraction(intent: ExperimentIntent) -> tuple[ExperimentIntent, list[str]]:
    """Return `intent` with every conversion rate as a fraction, plus a note
    for each value that was rescaled so the report shows the reading."""
    notes: list[str] = []
    rate = _rate_as_fraction(intent.expected_conversion_pct)
    if rate != intent.expected_conversion_pct:
        notes.append(
            f"Expected conversion was proposed as {intent.expected_conversion_pct:g}; read as {rate:.1%}."
        )
    arms = []
    for arm in intent.arms:
        arm_rate = _rate_as_fraction(arm.expected_conversion_pct)
        if arm_rate != arm.expected_conversion_pct:
            notes.append(f"Arm '{arm.name}' conversion {arm.expected_conversion_pct:g} read as {arm_rate:.1%}.")
        arms.append(arm.model_copy(update={"expected_conversion_pct": arm_rate}))
    return intent.model_copy(update={"expected_conversion_pct": rate, "arms": arms}), notes


def _find_capacity_model(prior_results: list[AgentResult]) -> CapacityModel | None:
    for result in prior_results:
        if result.key == "capacity_model":
            return CapacityModel.model_validate(result.data)
    return None
