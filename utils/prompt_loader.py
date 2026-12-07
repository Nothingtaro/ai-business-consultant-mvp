"""Prompt assembly, ordered for prompt caching.

Anthropic's prompt cache matches on content **blocks**, not on bytes within a
single block. A cache hit requires the block sequence up to (and including) the
marked breakpoint to be identical, block for block, to what a previous request
cached. Packing the whole growing "business brief + every prior agent's output"
section into one text block - which is what this module used to do - means that
single block's text is different on every call (it keeps growing), so it never
matches anything and never hits.

Fix (see AUDIT_FINDINGS.md finding C1, confirmed against `logs/app.log`: every
live call showed `cache_read_input_tokens=0`): render the stable context as a
*sequence of separate blocks*, one per prior agent plus one for the business
brief, each block's text byte-identical across every call it appears in. Agent
5's request sends the same four blocks agent 4 sent, unchanged, plus one new
block for agent 4's own output. The cache breakpoint sits on the last of these
stable blocks, so the shared prefix (everything before this agent's own
output) is read from cache instead of rewritten.

So `render_prompt` returns two things rather than one string:

    cached_blocks       one block per stable unit of context - the business
                         brief, then each prior agent's output in order.
                         Identical text for every agent that has already seen
                         that unit, so the sequence only ever grows by one
                         block per step.

    agent_instructions   this agent's own template. Different on every call, so
                         it goes after the cached blocks, where it cannot
                         invalidate anything.

The output schema used to be appended here as JSON with a "return only valid
JSON" instruction. It is gone: the API enforces the schema server-side now, so
restating it in the prompt would only spend tokens.
"""

from __future__ import annotations

from pathlib import Path

from core.schemas import AgentResult, BusinessProblemInput


def load_prompt_template(prompts_dir: Path, name: str) -> str:
    path = prompts_dir / f"{name}.md"
    if not path.exists():
        raise FileNotFoundError(f"Prompt file not found: {path}")
    return path.read_text(encoding="utf-8").strip()


def load_system_prompt(config) -> str:
    """`prompts/system.md`, then the knowledge base's standards, then this
    run's archetype playbook if one was chosen (knowledge/playbooks/).

    Standards and playbooks are methodology written for this repo, not market
    data, and every file is hashed into the run manifest, so a KB edit is a
    prompt change for resume and eval purposes. A missing knowledge directory
    degrades to the bare system prompt rather than failing the run.
    """
    parts = [load_prompt_template(config.prompts_dir, "system")]
    standards_dir = config.knowledge_dir / "standards"
    if standards_dir.is_dir():
        for path in sorted(standards_dir.glob("*.md")):
            parts.append(path.read_text(encoding="utf-8").strip())
    if config.playbook:
        playbook_path = config.knowledge_dir / "playbooks" / f"{config.playbook}.md"
        if playbook_path.is_file():
            parts.append(
                "## Problem playbook for this request\n\n"
                "A starting structure for this type of problem, not a template to fill in: "
                "keep what fits the client's situation, drop what does not, and add what it misses.\n\n"
                + playbook_path.read_text(encoding="utf-8").strip()
            )
    return "\n\n".join(parts)


def render_context_blocks(
    business_input: BusinessProblemInput,
    prior_results: list[AgentResult],
) -> list[str]:
    """The cacheable prefix as a sequence of stable blocks, business brief first.

    Each block's text never changes once emitted: the business brief block is
    the same for every agent in the run, and each prior-result block is the
    same for every agent that runs after it. A later step's block sequence is
    always the earlier step's sequence plus one new block appended at the end -
    the property the cache breakpoint depends on.
    """
    blocks = [business_input.to_markdown().strip()]
    blocks.extend(result.to_markdown() for result in prior_results)
    return blocks


def render_context(
    business_input: BusinessProblemInput,
    prior_results: list[AgentResult],
) -> str:
    """The cacheable prefix as one string, for callers that just need the text
    (tests asserting on prompt content, non-cached rendering paths). Not what
    is sent to the API - see `render_context_blocks` for that."""
    return "\n\n".join(render_context_blocks(business_input, prior_results))


def render_prompt(
    template: str,
    business_input: BusinessProblemInput,
    prior_results: list[AgentResult],
) -> tuple[list[str], str]:
    """Return `(cached_blocks, agent_instructions)` for one agent."""
    return render_context_blocks(business_input, prior_results), template.strip()
