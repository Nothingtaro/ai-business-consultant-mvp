"""The routing call: one small structured request that classifies what the
user is asking for.

The model's `RoutingDecision` is a proposal. Nothing here decides what runs:
`core/orchestrator.py::plan_execution` applies per-intent whitelists, the
dependency graph and the fallback rules to it. A router failure is never a
failed request - the orchestrator falls back to the full workflow.
"""

from __future__ import annotations

from core.config import AppConfig
from core.schemas import AgentResult, BusinessProblemInput, DataProfile, RoutingDecision
from utils.llm_client import AgentUsage, call_agent
from utils.prompt_loader import load_prompt_template
from utils.untrusted import neutralize


def route_request(
    business_input: BusinessProblemInput,
    config: AppConfig,
    *,
    data_profile: DataProfile | None = None,
    prior_results: list[AgentResult] | None = None,
) -> tuple[RoutingDecision, AgentUsage]:
    system_prompt = load_prompt_template(config.prompts_dir, "router")
    context = [business_input.to_markdown().strip(), available_assets(data_profile, prior_results or [])]
    instructions = load_prompt_template(config.prompts_dir, "router_task")
    return call_agent(system_prompt, context, instructions, RoutingDecision, config=config)


def available_assets(data_profile: DataProfile | None, prior_results: list[AgentResult]) -> str:
    """What the request can build on, stated as facts the router can rely on
    rather than infer. Column names are user data, so they are fenced."""
    lines = ["## Available assets", ""]
    if data_profile is None:
        lines.append("- Uploaded dataset: none.")
    else:
        columns = neutralize(", ".join(data_profile.column_names[:40]))
        lines.append(
            f"- Uploaded dataset: yes, {data_profile.row_count:,} rows x {data_profile.column_count} columns."
        )
        lines.append(f"  <untrusted_uploaded_data>Columns: {columns}</untrusted_uploaded_data>")
    agent_keys = [result.key for result in prior_results if result.key not in ("data_profile", "data_analysis_result")]
    if agent_keys:
        lines.append(f"- Existing analysis from an earlier run in this session: {', '.join(agent_keys)}.")
    else:
        lines.append("- Existing analysis from an earlier run: none.")
    return "\n".join(lines)
