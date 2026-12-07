"""Structured evaluation of strategic options against weighted criteria.

The same split as the financial engines: the model proposes criteria, weights
and a 1-5 score per option per criterion, each with a rationale; Python
normalises the weights, computes every weighted total and the ranking. The
model's draft schema has no field for a total or a rank, so a recommendation
cannot quote a score that the arithmetic did not produce.
"""

from __future__ import annotations

from core.config import AppConfig
from core.schemas import (
    AgentResult,
    BusinessProblemInput,
    CriterionScore,
    EvaluationCriterion,
    OptionsEvaluationDraft,
    OptionsEvaluationOutput,
    ScoredOption,
)
from utils.llm_client import AgentUsage, call_agent
from utils.prompt_loader import load_prompt_template, load_system_prompt, render_prompt

MIN_SCORE, MAX_SCORE = 1, 5


def run(
    business_input: BusinessProblemInput,
    prior_results: list[AgentResult],
    config: AppConfig,
) -> tuple[AgentResult, AgentUsage]:
    system_prompt = load_system_prompt(config)
    template = load_prompt_template(config.prompts_dir, "options_evaluation")
    context, instructions = render_prompt(template, business_input, prior_results)
    draft, usage = call_agent(system_prompt, context, instructions, OptionsEvaluationDraft, config=config)
    output = score_options(draft)
    result = AgentResult(
        key="options_evaluation",
        title="Options Evaluation",
        content=options_markdown(output),
        data=output.model_dump(),
    )
    return result, usage


def score_options(draft: OptionsEvaluationDraft) -> OptionsEvaluationOutput:
    warnings: list[str] = []
    criteria = [criterion for criterion in draft.criteria if criterion.name.strip()]
    if not criteria:
        return OptionsEvaluationOutput(
            decisive_tradeoff=draft.decisive_tradeoff,
            warnings=["No evaluation criteria were proposed; options were not scored."],
        )

    weights = _normalised_weights(criteria, warnings)
    names = {criterion.name.strip().lower(): criterion.name for criterion in criteria}

    scored: list[ScoredOption] = []
    for option in draft.options:
        clean_scores, total, covered = [], 0.0, 0.0
        by_criterion = {score.criterion.strip().lower(): score for score in option.scores}
        for key, name in names.items():
            score = by_criterion.get(key)
            if score is None:
                warnings.append(f"'{option.option}' has no score for '{name}'; scored on the remaining criteria.")
                continue
            value = min(MAX_SCORE, max(MIN_SCORE, int(score.score)))
            if value != score.score:
                warnings.append(f"'{option.option}' score for '{name}' was {score.score}; clamped to {value}.")
            clean_scores.append(CriterionScore(criterion=name, score=value, rationale=score.rationale))
            total += weights[name] * value
            covered += weights[name]
        weighted = round(total / covered, 2) if covered else 0.0
        scored.append(
            ScoredOption(
                option=option.option,
                description=option.description,
                is_do_nothing=option.is_do_nothing,
                scores=clean_scores,
                weighted_score=weighted,
                key_risk=option.key_risk,
            )
        )

    scored.sort(key=lambda item: item.weighted_score, reverse=True)
    for rank, item in enumerate(scored, start=1):
        item.rank = rank

    if not any(item.is_do_nothing for item in scored):
        warnings.append("No 'do nothing' baseline was evaluated; options are compared only with each other.")
    if len(scored) < 2:
        warnings.append("Fewer than two options were evaluated; this is a single-option assessment, not a choice.")

    leading = scored[0].option if scored else ""
    margin = round(scored[0].weighted_score - scored[1].weighted_score, 2) if len(scored) > 1 else 0.0
    if len(scored) > 1 and margin < 0.25:
        warnings.append(
            f"The leading option wins by {margin} points on a 1-5 scale: the ranking is sensitive to the weights."
        )

    return OptionsEvaluationOutput(
        criteria=[
            EvaluationCriterion(name=c.name, weight_pct=round(weights[c.name] * 100, 1), rationale=c.rationale)
            for c in criteria
        ],
        options=scored,
        leading_option=leading,
        margin_over_next=margin,
        decisive_tradeoff=draft.decisive_tradeoff,
        warnings=warnings,
    )


def _normalised_weights(criteria: list[EvaluationCriterion], warnings: list[str]) -> dict[str, float]:
    raw = {criterion.name: max(0.0, float(criterion.weight_pct)) for criterion in criteria}
    total = sum(raw.values())
    if total <= 0:
        warnings.append("Criterion weights were missing or zero; equal weights were used.")
        return {name: 1 / len(raw) for name in raw}
    if abs(total - 100) > 1:
        warnings.append(f"Criterion weights summed to {total:g}%; normalised to 100%.")
    return {name: value / total for name, value in raw.items()}


def options_markdown(output: OptionsEvaluationOutput) -> str:
    """Context for downstream agents: the computed ranking, quoted verbatim."""
    if not output.options:
        return "Options evaluation: no options scored.\n" + "\n".join(f"- {w}" for w in output.warnings)
    header = "| Rank | Option | Weighted score (1-5) | Key risk |\n|---:|---|---:|---|"
    rows = [
        f"| {o.rank} | {o.option}{' (do nothing)' if o.is_do_nothing else ''} | {o.weighted_score:.2f} | {o.key_risk} |"
        for o in output.options
    ]
    criteria = ", ".join(f"{c.name} {c.weight_pct:g}%" for c in output.criteria)
    lines = [
        "Weighted scores below are computed in code from the criterion scores; quote them, do not re-derive them.",
        "",
        f"Criteria and weights: {criteria}",
        "",
        header,
        *rows,
        "",
        f"Leading option: {output.leading_option} (margin {output.margin_over_next:.2f})",
        f"Decisive trade-off: {output.decisive_tradeoff}",
    ]
    if output.warnings:
        lines += ["", "Warnings:", *[f"- {w}" for w in output.warnings]]
    return "\n".join(lines)
