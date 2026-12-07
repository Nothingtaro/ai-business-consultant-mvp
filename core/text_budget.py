"""Word budgets for the text the client documents print.

The decision memo and the deck are read by senior executives, who decide
from the summary page and the titles. The agents that write that text are
told a budget per field in their prompts; this module holds the same numbers
so an evaluation can count how often a run goes over, and a test checks that
each prompt states the number this module expects.

Budgets are measured, never enforced by cutting: a sentence trimmed to fit
reads as broken, and a figure trimmed off is lost. A run that overruns is a
prompt to fix, not text to shorten.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from core.schemas import FinalConsultingReport


@dataclass(frozen=True)
class Budget:
    """At most `words` words per item, and at most `items` items for a list (0: a single text)."""

    path: str
    prompt: str  # the prompt file that states this budget
    words: int
    items: int = 0
    field: str = ""  # how the prompt names the field, when not the last part of `path`

    @property
    def mention(self) -> str:
        return self.field or self.path.rsplit(".", 1)[-1]


@dataclass(frozen=True)
class Overrun:
    path: str
    detail: str


def _memo(r: FinalConsultingReport):
    return r.executive_memo


def _deck(r: FinalConsultingReport):
    return r.deck_outline


BUDGETS: list[tuple[Budget, Callable[[FinalConsultingReport], object]]] = [
    (Budget("executive_memo.recommendation", "executive_memo.md", 80), lambda r: _memo(r) and _memo(r).recommendation),
    (Budget("executive_memo.rationale", "executive_memo.md", 40, 3), lambda r: _memo(r) and _memo(r).rationale),
    (Budget("executive_memo.expected_impact", "executive_memo.md", 25, 3), lambda r: _memo(r) and _memo(r).expected_impact),
    (Budget("executive_memo.financial_implications", "executive_memo.md", 100),
     lambda r: _memo(r) and _memo(r).financial_implications),
    (Budget("executive_memo.risks_and_mitigations", "executive_memo.md", 25, 5),
     lambda r: _memo(r) and [t for m in _memo(r).risks_and_mitigations for t in (m.risk, m.why_it_matters, m.mitigation)]),
    (Budget("executive_memo.priority_actions", "executive_memo.md", 25, 6, "action_plan.priority_actions"),
     lambda r: _memo(r) and [t for a in _memo(r).priority_actions for t in (a.action, a.success_metric)]),
    (Budget("executive_memo.decision_roadmap", "executive_memo.md", 40, 4), lambda r: _memo(r) and _memo(r).decision_roadmap),
    (Budget("deck_outline.governing_thought", "deck_outline.md", 30), lambda r: _deck(r) and _deck(r).governing_thought),
    (Budget("deck_outline.supporting_arguments", "deck_outline.md", 25, 5),
     lambda r: _deck(r) and _deck(r).supporting_arguments),
    (Budget("deck_outline.decisions_requested", "deck_outline.md", 20, 4),
     lambda r: _deck(r) and _deck(r).decisions_requested),
    (Budget("deck_outline.action_title", "deck_outline.md", 15),
     lambda r: _deck(r) and [s.action_title for s in _deck(r).slides]),
    (Budget("deck_outline.so_what", "deck_outline.md", 20), lambda r: _deck(r) and [s.so_what for s in _deck(r).slides]),
    (Budget("deck_outline.key_bullets", "deck_outline.md", 8, 3),
     lambda r: _deck(r) and [s.key_bullets for s in _deck(r).slides]),
    # The labels the deck's risk matrix is drawn from.
    (Budget("deck_outline.exhibits.risks", "deck_outline.md", 6, 5, "`risk`"),
     lambda r: _deck(r) and [x.risk for x in _deck(r).exhibits.risks]),
    (Budget("deck_outline.exhibits.controls", "deck_outline.md", 12, 5, "`control`"),
     lambda r: _deck(r) and [x.control for x in _deck(r).exhibits.risks]),
    (Budget("insight_synthesis.key_insights", "insight_synthesizer.md", 40, 5),
     lambda r: r.insight_synthesis and r.insight_synthesis.key_insights),
    (Budget("options_evaluation.decisive_tradeoff", "options_evaluation.md", 30),
     lambda r: r.options_evaluation and r.options_evaluation.decisive_tradeoff),
    (Budget("options_evaluation.option_names", "options_evaluation.md", 8, 5, "`option`"),
     lambda r: r.options_evaluation and [o.option for o in r.options_evaluation.options]),
    (Budget("options_evaluation.criteria", "options_evaluation.md", 5, 6, "`criteria`"),
     lambda r: r.options_evaluation and [c.name for c in r.options_evaluation.criteria]),
    (Budget("problem_framing.scq", "problem_framing.md", 50, 0, "Situation and Complication"),
     lambda r: r.problem_framing and [r.problem_framing.scq.situation, r.problem_framing.scq.complication]),
]

# Per-item budgets that apply to every entry of a list of lists (one list per slide).
_NESTED = {"deck_outline.key_bullets"}
# Lists whose item count is not capped because each entry is several fields of one item.
_FLATTENED = {"executive_memo.risks_and_mitigations": 3, "executive_memo.priority_actions": 2}


def words(text: object) -> int:
    return len(str(text or "").split())


def overruns(report: FinalConsultingReport) -> list[Overrun]:
    """Every field over its word budget, and every list over its item budget."""
    found: list[Overrun] = []
    for budget, read in BUDGETS:
        value = read(report)
        if not value:
            continue
        if isinstance(value, str):
            if words(value) > budget.words:
                found.append(Overrun(budget.path, f"{words(value)} words, budget {budget.words}"))
            continue
        groups = value if budget.path in _NESTED else [value]
        for group in groups:
            items = [t for t in group if str(t or "").strip()]
            count = len(items) // _FLATTENED.get(budget.path, 1)
            if budget.items and count > budget.items:
                found.append(Overrun(budget.path, f"{count} items, budget {budget.items}"))
            for text in items:
                if words(text) > budget.words:
                    found.append(Overrun(budget.path, f"{words(text)} words, budget {budget.words}"))
    return found


def printed_words(report: FinalConsultingReport) -> int:
    """Words across every budgeted field: the text the memo and deck can print."""
    total = 0
    for _, read in BUDGETS:
        value = read(report)
        if isinstance(value, str):
            total += words(value)
        elif value:
            for item in value:
                total += sum(words(t) for t in item) if isinstance(item, list) else words(item)
    return total
