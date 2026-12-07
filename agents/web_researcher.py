"""Web research agent (v2, opt-in per run).

Two calls, because structured outputs and citations cannot share one request:

1. `call_web_research`: the model searches and reads with Anthropic's
   server-side web tools and writes cited prose. The API's own search results
   give the list of sources.
2. `call_agent`: the model turns that prose into a `ResearchBriefDraft`, citing
   sources only by id from the numbered list built in code.

Code keeps only claims that cite at least one real id, so a URL can never be
invented. Web text is untrusted: the brief that later agents read is fenced
as `<untrusted_web_content>`, like uploaded data.
"""

from __future__ import annotations

from core.config import AppConfig
from core.schemas import AgentResult, BusinessProblemInput, ResearchBriefDraft, WebResearchOutput, WebSource
from utils.llm_client import AgentUsage, call_agent, call_web_research, combine_usage
from utils.prompt_loader import load_prompt_template, load_system_prompt, render_prompt
from utils.untrusted import WEB_CONTENT, fence as fence_as

STEP_KEY = "web_research"
STEP_TITLE = "Web Research"
MAX_SOURCES_IN_BRIEF = 20


def run(
    business_input: BusinessProblemInput,
    prior_results: list[AgentResult],
    config: AppConfig,
) -> tuple[AgentResult, AgentUsage]:
    system_prompt = load_system_prompt(config)
    context, search_instructions = render_prompt(
        load_prompt_template(config.prompts_dir, "web_research"), business_input, prior_results
    )
    research, search_usage = call_web_research(system_prompt, context, search_instructions, config=config)

    sources = [
        WebSource(id=index, url=s["url"], title=s["title"], page_age=s["page_age"], cited=s["cited"])
        for index, s in enumerate(_prefer_cited(research.sources)[:MAX_SOURCES_IN_BRIEF], start=1)
    ]
    brief_context = [*context, fence(f"{research.text}\n\nSources:\n{source_list(sources)}")]
    draft, brief_usage = call_agent(
        system_prompt, brief_context, load_prompt_template(config.prompts_dir, "web_research_brief"),
        ResearchBriefDraft, config=config,
    )

    output = verified_brief(draft, sources, searches=research.searches, fetches=research.fetches)
    return (
        AgentResult(key=STEP_KEY, title=STEP_TITLE, content=fence(brief_markdown(output)), data=output.model_dump()),
        combine_usage(search_usage, brief_usage),
    )


def verified_brief(draft: ResearchBriefDraft, sources: list[WebSource], *, searches: int, fetches: int) -> WebResearchOutput:
    """Keep each claim's real source ids; drop claims left with none."""
    known = {source.id for source in sources}
    facts, dropped = [], 0
    for fact in draft.facts:
        ids = [i for i in dict.fromkeys(fact.source_ids) if i in known]
        if ids:
            facts.append(fact.model_copy(update={"source_ids": ids}))
        else:
            dropped += 1
    used = {i for fact in facts for i in fact.source_ids}
    return WebResearchOutput(
        summary=draft.summary, facts=facts, gaps=draft.gaps,
        sources=[s for s in sources if s.id in used], searches=searches, fetches=fetches, dropped_claims=dropped,
    )


def _prefer_cited(sources: list[dict]) -> list[dict]:
    return [s for s in sources if s["cited"]] + [s for s in sources if not s["cited"]]


def source_list(sources: list[WebSource]) -> str:
    return "\n".join(f"[{s.id}] {s.title or s.url} - {s.url}" + (f" ({s.page_age})" if s.page_age else "") for s in sources)


def brief_markdown(output: WebResearchOutput) -> str:
    lines = ["Web research (public sources, unverified by the team)", "", output.summary, ""]
    for fact in output.facts:
        when = f" ({fact.as_of})" if fact.as_of else ""
        refs = "".join(f"[{i}]" for i in fact.source_ids)
        lines.append(f"- {fact.claim}{when} {refs} - confidence {fact.confidence}")
    if output.gaps:
        lines += ["", "Not found online:", *[f"- {gap}" for gap in output.gaps]]
    lines += ["", "Sources:", source_list(output.sources)]
    return "\n".join(lines)


def fence(text: str) -> str:
    """Web text, escaped so a page cannot close the fence (utils/untrusted.py)."""
    return fence_as(WEB_CONTENT, text)
