"""One line per finished agent, for the run's activity timeline in the UI.

Read from the agent's structured output only, never from a model call: the
timeline costs nothing. Each line says what the agent produced ("4 branches:
Demand, Unit economics, ..."), so a reader can follow the work without opening
the report.
"""

from __future__ import annotations

from typing import Any

from core.schemas import AgentResult

MAX_CHARS = 160


def step_summary(result: AgentResult | None) -> str:
    if result is None:
        return ""
    data = result.data or {}
    key = result.key.removesuffix("_revision")
    try:
        text = _SUMMARIES.get(key, _first_text)(data)
    except (KeyError, TypeError, IndexError, AttributeError):
        text = _first_text(data)
    return _clip(" ".join(str(text or "").split()))


def _clip(text: str) -> str:
    if len(text) <= MAX_CHARS:
        return text
    return text[:MAX_CHARS].rsplit(" ", 1)[0] + "…"


def _count(items: list, noun: str) -> str:
    n = len(items or [])
    return f"{n} {noun}{'' if n == 1 else 's'}"


def _names(items: list[dict], field: str, limit: int = 3) -> str:
    names = [str(item.get(field, "")).strip() for item in items or [] if item.get(field)]
    more = f" +{len(names) - limit}" if len(names) > limit else ""
    return ", ".join(names[:limit]) + more


def _first_text(data: dict[str, Any]) -> str:
    for value in data.values():
        if isinstance(value, str) and len(value) > 20:
            return value
        if isinstance(value, list) and value and isinstance(value[0], str):
            return value[0]
    return ""


def _issue_tree(d):
    return f"{_count(d['branches'], 'branch')}: {_names(d['branches'], 'name')}"


def _hypotheses(d):
    items = d["hypotheses"]
    first = items[0]["hypothesis"] if items else ""
    noun = "hypothesis" if len(items) == 1 else "hypotheses"
    return f"{len(items)} {noun}. {first}"


def _deck(d):
    return f"{_count(d['slides'], 'slide')}. {d.get('governing_thought', '')}"


def _critic(d):
    fix = d.get("most_important_fix") or (d.get("critical_gaps") or [""])[0]
    return f"Scored {d['overall_score']}/5. {fix}"


def _options(d):
    lead = d.get("leading_option", "")
    return f"{_count(d['options'], 'option')} scored; {lead} leads." if lead else _count(d["options"], "option") + " scored"


def _web(d):
    return f"{_count(d.get('sources', []), 'source')}. {d.get('summary', '')}"


def _capacity(d):
    steady = d.get("max_supportable_customers_steady_state")
    return f"Supports about {steady:,} customers at steady state" if isinstance(steady, (int, float)) else _first_text(d)


_SUMMARIES = {
    "conversation": lambda d: d["reply"],
    "advisor": lambda d: d["answer"],
    "problem_framing": lambda d: d["decision_question"],
    "issue_tree": _issue_tree,
    "hypotheses": _hypotheses,
    "root_cause": lambda d: (d.get("most_likely_root_causes") or [d["symptom"]])[0],
    "data_analyst": lambda d: d["headline"],
    "web_research": _web,
    "insight_synthesis": lambda d: d["key_insights"][0],
    "options_evaluation": _options,
    "capacity_model": _capacity,
    "executive_memo": lambda d: d["recommendation"],
    "deck_outline": _deck,
    "critic": _critic,
}
