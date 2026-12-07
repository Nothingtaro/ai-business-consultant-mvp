"""Word budgets for the text the memo and deck print, offline.

The prompts tell each agent its budgets; `core/text_budget.py` holds the same
numbers to count overruns in an evaluation. These tests keep the two in step
and check the counting."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.schemas import (BusinessInput, DeckOutlineOutput, DeckSlide, ExecutiveMemoOutput, FinalConsultingReport,
                          PriorityAction, RiskMitigation)
from core.text_budget import BUDGETS, overruns, printed_words

PROMPTS = Path(__file__).resolve().parent.parent / "prompts"


@pytest.mark.parametrize("budget", [b for b, _ in BUDGETS], ids=[b.path for b, _ in BUDGETS])
def test_every_budget_is_stated_in_its_prompt(budget):
    lines = (PROMPTS / budget.prompt).read_text(encoding="utf-8").splitlines()
    stated = [line for line in lines if budget.mention in line and f"at most {budget.words} words" in line]
    assert stated, f"{budget.prompt} does not state 'at most {budget.words} words' for {budget.mention}"


def _report(**memo) -> FinalConsultingReport:
    brief = BusinessInput(problem="Should we launch?", budget="", geography="", target_customers="", constraints="",
                          expected_output="")
    fields = {"recommendation": "Launch a pilot.", "financial_implications": "Break-even at 40 customers."} | memo
    return FinalConsultingReport(business_input=brief, executive_memo=ExecutiveMemoOutput(**fields))


def test_a_memo_within_budget_has_no_overruns():
    report = _report(rationale=["Demand is proven.", "Costs are capped.", "Risk is reversible."])
    assert overruns(report) == []
    assert printed_words(report) == 3 + 4 + 9


def test_a_long_field_and_a_long_list_are_both_counted():
    report = _report(recommendation=" ".join(["word"] * 81), rationale=["One.", "Two.", "Three.", "Four."])
    found = {(o.path, o.detail) for o in overruns(report)}
    assert ("executive_memo.recommendation", "81 words, budget 80") in found
    assert ("executive_memo.rationale", "4 items, budget 3") in found


def test_multi_field_items_count_once_per_item():
    risks = [RiskMitigation(risk="Price", why_it_matters="Payback", mitigation="Test price")] * 5
    actions = [PriorityAction(action="Call buyers", priority="P1", impact="high", effort="low",
                              success_metric=" ".join(["x"] * 26))]
    found = [o.detail for o in overruns(_report(risks_and_mitigations=risks, priority_actions=actions))]
    assert found == ["26 words, budget 25"]  # five risks is within budget; the long metric is not


def test_slide_bullets_are_budgeted_per_slide():
    slides = [DeckSlide(slide_number=1, slide_id="options", title="Options", core_message="", suggested_visual="",
                        key_bullets=["a", "b", "c", "d"]),
              DeckSlide(slide_number=2, slide_id="risks", title="Risks", core_message="", suggested_visual="",
                        key_bullets=["a", "b"])]
    report = _report().model_copy(update={"deck_outline": DeckOutlineOutput(slides=slides)})
    assert [o.detail for o in overruns(report)] == ["4 items, budget 3"]



def test_risk_labels_are_budgeted_per_label_and_per_list():
    from core.schemas import DeckExhibits, RiskRating

    risks = [RiskRating(risk="Churn", likelihood="high", impact="low", control="Track cohorts")] * 6
    risks[0] = RiskRating(risk="one two three four five six seven", likelihood="low", impact="low",
                          control=" ".join(["x"] * 13))
    report = _report().model_copy(update={"deck_outline": DeckOutlineOutput(exhibits=DeckExhibits(risks=risks))})
    found = {(o.path, o.detail) for o in overruns(report)}
    assert found == {("deck_outline.exhibits.risks", "6 items, budget 5"),
                     ("deck_outline.exhibits.risks", "7 words, budget 6"),
                     ("deck_outline.exhibits.controls", "6 items, budget 5"),
                     ("deck_outline.exhibits.controls", "13 words, budget 12")}
