from __future__ import annotations

from core.config import AppConfig
from core.schemas import AgentResult, BusinessProblemInput, ProblemFramingOutput
from utils.json_parser import model_to_markdown
from utils.llm_client import AgentUsage, call_agent
from utils.prompt_loader import load_prompt_template, load_system_prompt, render_prompt


def run(
    business_input: BusinessProblemInput,
    prior_results: list[AgentResult],
    config: AppConfig,
) -> tuple[AgentResult, AgentUsage]:
    system_prompt = load_system_prompt(config)
    template = load_prompt_template(config.prompts_dir, "problem_framing")
    context, instructions = render_prompt(template, business_input, prior_results)
    parsed, usage = call_agent(system_prompt, context, instructions, ProblemFramingOutput, config=config)
    result = AgentResult(
        key="problem_framing",
        title="Decision Question",
        content=model_to_markdown(parsed),
        data=parsed.model_dump(),
    )
    return result, usage
