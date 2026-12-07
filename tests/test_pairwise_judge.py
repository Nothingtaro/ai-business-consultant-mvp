"""The pairwise judge in scripts/run_v2_eval.py, offline: pairing, the order
swap that cancels position bias, and the cost estimate (no API call)."""

from __future__ import annotations

import pytest

from core.demo_runs import save_demo_run
from core.schemas import BusinessInput, DeckOutlineOutput, ExecutiveMemoOutput, FinalConsultingReport
from scripts import run_v2_eval as ev
from utils.llm_client import AgentUsage

BRIEF = BusinessInput(problem="Should we launch?", budget="USD 1M", geography="Thailand",
                      target_customers="SMEs", constraints="12 months", expected_output="Go / no-go")


def report(**fields) -> FinalConsultingReport:
    return FinalConsultingReport(business_input=BRIEF, **fields)


def scripted_judge(monkeypatch, answers: list[str]) -> list[list[str]]:
    """Each call returns the next answer and records the blocks it was sent."""
    sent: list[list[str]] = []

    def fake_call_agent(system_prompt, blocks, instructions, output_model, config=None, **kwargs):
        sent.append(list(blocks))
        usage = AgentUsage(model="claude-haiku-5-5", input_tokens=1_000, output_tokens=100,
                           cache_creation_input_tokens=0, cache_read_input_tokens=0, latency_seconds=0.0)
        return output_model(better=answers[len(sent) - 1], reasons=["specific"]), usage

    monkeypatch.setattr(ev, "call_agent", fake_call_agent)
    return sent


def test_a_pair_is_won_only_when_both_orders_agree(monkeypatch):
    sent = scripted_judge(monkeypatch, ["second", "first"])  # B both times: second, then first after the swap
    verdict = ev.judge_pair(None, "system", "brief", "doc A", "doc B")
    assert verdict["outcome"] == "B" and verdict["orders"] == ["B", "B"]
    assert sent[0][1].endswith("doc A") and sent[1][1].endswith("doc B")  # the swap really happened
    assert verdict["cost_usd"] > 0


def test_a_judge_that_follows_the_position_records_a_tie(monkeypatch):
    scripted_judge(monkeypatch, ["first", "first"])  # always prefers Document 1
    verdict = ev.judge_pair(None, "system", "brief", "doc A", "doc B")
    assert verdict["orders"] == ["A", "B"] and verdict["outcome"] == "tie"


def test_the_revision_pairs_the_reviewed_memo_with_the_revised_one(tmp_path):
    before = ExecutiveMemoOutput(recommendation="Launch now.", financial_implications="n/a")
    after = ExecutiveMemoOutput(recommendation="Pilot first.", financial_implications="n/a")
    save_demo_run("Revised case", report(executive_memo=after, memo_before_revision=before), directory=tmp_path)
    save_demo_run("Passing case", report(executive_memo=after), directory=tmp_path)  # never revised: no pair
    [(name, brief, a, b)] = ev.pairwise_pairs("revision", tmp_path, None)
    assert name == "Revised case" and "Should we launch?" in brief
    assert "Launch now." in a and "Pilot first." in b


def test_decks_are_paired_by_case_across_two_directories(tmp_path):
    save_demo_run("Case", report(deck_outline=DeckOutlineOutput(governing_thought="Old.")), directory=tmp_path / "a")
    save_demo_run("Case", report(deck_outline=DeckOutlineOutput(governing_thought="New.")), directory=tmp_path / "b")
    save_demo_run("Only in A", report(deck_outline=DeckOutlineOutput(governing_thought="x")), directory=tmp_path / "a")
    [(_, _, a, b)] = ev.pairwise_pairs("deck", tmp_path / "a", tmp_path / "b")
    assert "Old." in a and "New." in b


def test_the_estimate_prices_two_calls_a_pair_without_calling_the_api(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the estimate must not call the API")

    monkeypatch.setattr(ev, "call_agent", refuse)
    pairs = [("Case", "brief", "a" * 40_000, "b" * 40_000)]  # about 20K input tokens a call
    estimate = ev.estimate_pairwise_cost("claude-sonnet-5-5", "system", pairs)
    assert estimate["calls"] == 2
    # 2 x (~20.3K input at $2/MTok + 2.5K output at $10/MTok)
    assert estimate["cost_usd"] == pytest.approx(2 * (20_305 * 2 + 2_500 * 10) / 1_000_000, rel=0.01)


def test_the_deck_judge_reads_the_deck_as_rendered_and_is_told_its_role(monkeypatch):
    from core.demo_runs import load_demo_runs
    from pathlib import Path

    run = load_demo_runs(Path(__file__).resolve().parent.parent / "examples" / "eval_baselines" / "v2-routed-haiku-5-5" / "runs")[0]
    text = ev._part_text(run.report, "deck_outline")
    assert text.startswith("# ") and "Exhibit:" in text and "{" not in text  # pages, not the storyline's fields
    sent: list[str] = []

    def fake_call_agent(system_prompt, blocks, instructions, output_model, config=None, **kwargs):
        sent.append(instructions)
        usage = AgentUsage(model="claude-haiku-5-5", input_tokens=10, output_tokens=10,
                           cache_creation_input_tokens=0, cache_read_input_tokens=0, latency_seconds=0.0)
        return output_model(better="tie", reasons=[]), usage

    monkeypatch.setattr(ev, "call_agent", fake_call_agent)
    ev.judge_pair(None, "system", "brief", "a", "b", ev._DECK_INSTRUCTIONS)
    assert all("visual companion to a decision memo" in s for s in sent) and len(sent) == 2
