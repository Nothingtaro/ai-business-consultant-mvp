"""A plain chat reply for messages that are not consulting requests.

The router sends greetings, thanks, questions about the assistant itself and
anything unrelated to a business decision here, so "hi" or "how do I sort a
list in Python?" gets a normal answer in seconds instead of a consulting
analysis. Its system prompt is `prompts/system.md` alone: the knowledge
base's consulting standards and playbooks are for analysis and would only
make a chat reply stiff (and cost tokens on every message).
"""

from __future__ import annotations

from core.config import AppConfig
from core.schemas import AgentResult, BusinessProblemInput, ConversationReply
from utils.llm_client import AgentUsage, call_agent
from utils.prompt_loader import load_prompt_template, render_prompt


def run(
    business_input: BusinessProblemInput,
    prior_results: list[AgentResult],
    config: AppConfig,
) -> tuple[AgentResult, AgentUsage]:
    system_prompt = load_prompt_template(config.prompts_dir, "system")
    template = load_prompt_template(config.prompts_dir, "conversation")
    context, instructions = render_prompt(template, business_input, prior_results)
    parsed, usage = call_agent(system_prompt, context, instructions, ConversationReply, config=config)
    result = AgentResult(
        key="conversation",
        title="Reply",
        content=parsed.reply,
        data=parsed.model_dump(),
    )
    return result, usage
