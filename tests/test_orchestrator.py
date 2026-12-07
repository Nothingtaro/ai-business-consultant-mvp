"""Architecture v2 orchestration, offline: planning rules, the dependency
graph, parallel layers, router fallback, budget and resume."""

from __future__ import annotations

import dataclasses
import threading
import time

import pandas as pd
import pytest

import core.orchestrator as orch
import core.workflow as v1
from agents.data_analyst import run_choice
from agents.options_evaluator import score_options
from core.config import AppConfig
from core.run_state import load_run_state
from core.schemas import (
    WebResearchOutput,
    AdvisorAnswer,
    AgentResult,
    ConversationReply,
    CriterionScore,
    DataAnalysisChoice,
    DataInsightOutput,
    DeckOutlineOutput,
    EvaluationCriterion,
    ExecutiveMemoOutput,
    OptionDraft,
    OptionsEvaluationDraft,
    OptionsEvaluationOutput,
    RootCauseOutput,
    RoutingDecision,
)
from tests.test_workflow_smoke import FIXTURES, business_input, isolated_run_state  # noqa: F401
from utils.llm_client import AgentRefusalError, AgentUsage, RunBudgetExceededError

V2_FIXTURES = {
    **FIXTURES,
    "conversation": ConversationReply(reply="Hi! What decision are you working on?"),
    "advisor": AdvisorAnswer(answer="Around 1-2% monthly for SMB SaaS.", key_points=["Depends on segment."]),
    "data_analyst": DataInsightOutput(headline="Segment B renews best."),
    "root_cause": RootCauseOutput(symptom="Conversion fell 15% QoQ."),
    "options_evaluation": OptionsEvaluationOutput(leading_option="Pilot"),
    "web_research": WebResearchOutput(summary="Public sources agree."),
}


def decision(intent="problem_solving", **overrides) -> RoutingDecision:
    base = dict(
        intent=intent, archetype="growth_funnel", complexity="medium", expected_output="recommendation",
        is_diagnostic=False, needs_economics=False, capabilities=[], confidence="high", rationale="test",
    )
    base.update(overrides)
    return RoutingDecision(**base)


# --- Planning (deterministic) ------------------------------------------------


def test_general_question_runs_only_the_advisor():
    plan = orch.plan_execution(decision("general_question"), has_data=False)
    assert plan.mode == "single"
    assert plan.steps == ["advisor"]


def test_a_conversation_runs_only_the_chat_reply():
    plan = orch.plan_execution(decision("conversation"), has_data=False)
    assert plan.mode == "single"
    assert plan.steps == ["conversation"]


def test_a_low_confidence_conversation_never_escalates_to_an_analysis():
    # "hi" is short, and the router is told to rate very short requests low.
    plan = orch.plan_execution(decision("conversation", confidence="low"), has_data=True)
    assert plan.steps == ["conversation"]


def test_a_conversation_cannot_pull_in_analysis_agents_or_web_research():
    plan = orch.plan_execution(
        decision("conversation", capabilities=["executive_memo", "critic"]), has_data=False, web_research=True,
    )
    assert plan.steps == ["conversation"]
    assert any("Web research was skipped" in note for note in plan.notes)


def test_an_analysis_never_includes_the_chat_reply():
    for intent in ("problem_solving", "complex_problem"):
        plan = orch.plan_execution(decision(intent, capabilities=["conversation"]), has_data=False)
        assert "conversation" not in plan.steps


def test_a_conversation_in_a_thread_with_analysis_still_just_replies():
    plan = orch.plan_execution(decision("conversation"), has_data=False,
                               existing_keys=frozenset({"problem_framing", "executive_memo"}))
    assert plan.steps == ["conversation"]


def test_data_analysis_runs_only_the_data_analyst():
    plan = orch.plan_execution(decision("data_analysis"), has_data=True)
    assert plan.steps == ["data_analyst"]


def test_data_analysis_without_data_falls_back_to_a_direct_answer():
    plan = orch.plan_execution(decision("data_analysis"), has_data=False)
    assert plan.steps == ["advisor"]
    assert any("no dataset" in note for note in plan.notes)


def test_report_design_reuses_an_existing_report_instead_of_rerunning_it():
    existing = frozenset({"problem_framing", "insight_synthesis", "executive_memo"})
    plan = orch.plan_execution(decision("report_design", wants_slides=True), has_data=False, existing_keys=existing)
    assert plan.steps == ["deck_outline"]


def test_report_design_from_scratch_adds_only_the_hard_dependency():
    plan = orch.plan_execution(decision("report_design", wants_slides=True), has_data=False)
    assert plan.steps == ["problem_framing", "executive_memo", "deck_outline"]


def test_a_memo_request_writes_the_memo_and_no_deck():
    plan = orch.plan_execution(decision("report_design"), has_data=False)
    assert plan.steps == ["problem_framing", "executive_memo"]
    assert any("No slides were asked for" in note for note in plan.notes)


FULL_WITHOUT_DECK = [key for key in orch.FULL_STEPS if key != "deck_outline"]


def test_slides_are_written_only_when_asked_for_or_in_full_mode():
    assert orch.plan_execution(decision("complex_problem"), has_data=False).steps == FULL_WITHOUT_DECK
    assert orch.plan_execution(decision("complex_problem", wants_slides=True), has_data=False).steps == list(orch.FULL_STEPS)
    assert "deck_outline" in orch.plan_execution(None, has_data=False, user_mode="full").steps
    # a capability request alone does not write a deck
    asked = decision("complex_problem", capabilities=["deck_outline"])
    assert "deck_outline" not in orch.plan_execution(asked, has_data=False).steps


def test_problem_solving_is_selective_and_skips_engines_and_critic():
    plan = orch.plan_execution(decision("problem_solving"), has_data=False)
    assert plan.mode == "selective"
    assert plan.steps == [
        "problem_framing", "issue_tree", "hypotheses", "insight_synthesis", "options_evaluation", "executive_memo",
    ]
    assert not set(plan.steps) & {"financial_assumptions", "capacity_model", "experiment_design", "critic"}


def test_diagnostic_problems_get_root_cause_and_economics_get_the_financial_engine():
    plan = orch.plan_execution(
        decision("problem_solving", is_diagnostic=True, needs_economics=True), has_data=False
    )
    assert "root_cause" in plan.steps
    assert "financial_assumptions" in plan.steps
    assert "capacity_model" not in plan.steps


def test_uploaded_data_brings_in_the_data_analyst_for_problem_solving():
    plan = orch.plan_execution(decision("problem_solving"), has_data=True)
    assert "data_analyst" in plan.steps


def test_complex_problem_runs_the_full_workflow():
    plan = orch.plan_execution(decision("complex_problem", wants_slides=True), has_data=False)
    assert plan.mode == "full"
    assert plan.steps == list(orch.FULL_STEPS)


def test_a_restructuring_skips_the_unit_economics_capacity_and_pilot_models():
    plan = orch.plan_execution(
        decision("complex_problem", archetype="restructuring", needs_economics=True, wants_slides=True,
                 capabilities=["experiment_design"]),
        has_data=False,
    )
    assert not set(plan.steps) & {"financial_assumptions", "capacity_model", "experiment_design"}
    assert plan.steps == [key for key in orch.FULL_STEPS if key not in orch._ENGINES]
    assert any("liquidity" in note for note in plan.notes)


def test_a_restructuring_routed_as_problem_solving_gets_no_financial_engine_either():
    plan = orch.plan_execution(
        decision("problem_solving", archetype="restructuring", needs_economics=True), has_data=False
    )
    assert "financial_assumptions" not in plan.steps
    assert {"problem_framing", "options_evaluation", "executive_memo"} <= set(plan.steps)


def test_full_mode_still_runs_every_agent_for_a_restructuring():
    # Full is the user's choice and promises every agent; the archetype rule is for routed plans.
    plan = orch.plan_execution(decision("complex_problem", archetype="restructuring"), has_data=False, user_mode="full")
    assert plan.steps == list(orch.FULL_STEPS)


def test_capabilities_outside_the_intent_whitelist_are_dropped():
    plan = orch.plan_execution(
        decision("general_question", capabilities=["critic", "financial_assumptions"]), has_data=False
    )
    assert plan.steps == ["advisor"]
    assert len([n for n in plan.notes if n.startswith("Dropped")]) == 2


def test_requested_capabilities_bring_their_dependencies():
    plan = orch.plan_execution(decision("problem_solving", capabilities=["experiment_design"]), has_data=False)
    # experiment_design requires capacity_model, which requires problem_framing.
    assert {"experiment_design", "capacity_model"} <= set(plan.steps)


def test_low_confidence_escalates_one_level():
    plan = orch.plan_execution(decision("general_question", confidence="low"), has_data=False)
    assert plan.mode == "selective"
    plan = orch.plan_execution(decision("problem_solving", confidence="low"), has_data=False)
    assert plan.mode == "full"


def test_no_routing_decision_falls_back_to_full():
    plan = orch.plan_execution(None, has_data=False)
    assert plan.source == "fallback"
    assert plan.steps == FULL_WITHOUT_DECK  # no router, so nothing says slides were asked for


@pytest.mark.parametrize(
    ("mode", "expected_mode"), [("quick", "single"), ("focused", "selective"), ("full", "full")]
)
def test_user_selected_mode_skips_the_router(mode, expected_mode):
    plan = orch.plan_execution(None, has_data=False, user_mode=mode)
    assert plan.source == "user"
    assert plan.mode == expected_mode


def test_full_plan_runs_the_engines_in_parallel_with_the_analysis_branch():
    layers = orch.plan_execution(decision("complex_problem"), has_data=False).layers
    layer_of = {key: index for index, layer in enumerate(layers) for key in layer}
    assert layer_of["financial_assumptions"] == layer_of["issue_tree"] == 1
    assert layer_of["analytics_plan"] == layer_of["analysis_plan"]
    assert layer_of["critic"] == len(layers) - 1
    assert len(layers) < len(orch.FULL_STEPS)


def test_every_planned_step_comes_after_everything_it_requires_or_reads():
    for intent in orch.INTENT_DEFAULTS:
        plan = orch.plan_execution(
            decision(intent, is_diagnostic=True, needs_economics=True), has_data=True
        )
        layer_of = {key: index for index, layer in enumerate(plan.layers) for key in layer}
        for key in plan.steps:
            spec = orch.STEP_REGISTRY[key]
            reads = plan.steps if spec.reads is None else spec.reads
            for dep in set(spec.requires) | set(reads):
                if dep in layer_of and dep != key:
                    assert layer_of[dep] < layer_of[key], (intent, key, dep)


def test_the_deck_is_written_last_with_the_review_and_the_critic_never_reads_it():
    for plan in (orch.plan_execution(decision("complex_problem", wants_slides=True), has_data=False),
                 orch.plan_execution(decision("report_design", wants_slides=True, capabilities=["critic"]),
                                     has_data=False)):
        assert plan.layers[-1] == ["deck_outline"]
        assert plan.layers[-2] == ["critic"]
    assert "deck_outline" not in orch.STEP_REGISTRY["critic"].reads
    assert "critic" in orch.STEP_REGISTRY["deck_outline"].reads  # resolves or names the critic's gaps


# --- Execution ---------------------------------------------------------------


@pytest.fixture
def scripted_v2(monkeypatch):
    calls: list[str] = []
    contexts: dict[str, list[str]] = {}
    settings = {"decision": decision("complex_problem"), "route_error": None, "fail_at": None,
                "cost": 10, "delay": 0.0, "active": 0, "max_active": 0}
    lock = threading.Lock()

    def make_runner(key):
        def runner(business_input, prior_results, config, **kwargs):
            with lock:
                calls.append(key)
                contexts[key] = [r.key for r in prior_results]
                settings["active"] += 1
                settings["max_active"] = max(settings["max_active"], settings["active"])
            time.sleep(settings["delay"])
            with lock:
                settings["active"] -= 1
            if key == settings["fail_at"]:
                raise AgentRefusalError("declined")
            parsed = V2_FIXTURES[key]
            usage = AgentUsage(model=config.model, input_tokens=settings["cost"], output_tokens=0,
                               cache_creation_input_tokens=0, cache_read_input_tokens=0, latency_seconds=0.0)
            return AgentResult(key=key, title=key, content="", data=parsed.model_dump()), usage
        return runner

    monkeypatch.setattr(orch, "STEP_REGISTRY", {
        key: dataclasses.replace(spec, runner=make_runner(key)) for key, spec in orch.STEP_REGISTRY.items()
    })

    def fake_route(business_input, config, **kwargs):
        calls.append("router")
        if settings["route_error"]:
            raise settings["route_error"]
        usage = AgentUsage(model=config.model, input_tokens=10, output_tokens=0,
                           cache_creation_input_tokens=0, cache_read_input_tokens=0, latency_seconds=0.0)
        return settings["decision"], usage

    monkeypatch.setattr(orch, "route_request", fake_route)
    monkeypatch.setattr(v1, "_REVISION_TARGETS", (
        ("executive_memo", "Executive Memo (revised)", make_runner("executive_memo")),
        ("deck_outline", "Executive Deck Storyline (revised)", make_runner("deck_outline")),
    ))
    return calls, contexts, settings


def haiku(**overrides) -> AppConfig:
    return AppConfig(api_key="sk-ant-test", model="claude-haiku-5-5", **overrides)


def test_a_general_question_makes_two_calls_router_and_advisor(scripted_v2, business_input, isolated_run_state):
    calls, _, settings = scripted_v2
    settings["decision"] = decision("general_question")
    report = orch.run_orchestrated(business_input, haiku())
    assert calls == ["router", "advisor"]
    assert report.advisor_answer.answer.startswith("Around")
    assert report.execution_plan.mode == "single"
    assert [step.step_key for step in report.usage.steps] == ["router", "advisor"]
    assert report.executive_memo is None


def test_a_conversation_makes_two_calls_and_returns_a_plain_reply(scripted_v2, business_input, isolated_run_state):
    calls, contexts, settings = scripted_v2
    settings["decision"] = decision("conversation")
    report = orch.run_orchestrated(business_input, haiku())
    assert calls == ["router", "conversation"]
    assert contexts["conversation"] == []
    assert report.conversation_reply.reply.startswith("Hi!")
    assert report.advisor_answer is None and report.executive_memo is None


def test_full_run_executes_every_step_once_and_assembles_the_report(scripted_v2, business_input, isolated_run_state):
    calls, contexts, settings = scripted_v2
    settings["decision"] = decision("complex_problem", wants_slides=True)
    report = orch.run_orchestrated(business_input, haiku())
    assert sorted(calls) == sorted(["router", *orch.FULL_STEPS])
    assert report.critic is not None and report.options_evaluation is not None
    assert [r.key for r in report.intermediate_results] == list(orch.FULL_STEPS)
    # Declared reads narrow the context: the financial engine sees only the framing.
    assert contexts["financial_assumptions"] == ["problem_framing"]


def test_independent_steps_actually_run_concurrently(scripted_v2, business_input, isolated_run_state):
    _, _, settings = scripted_v2
    settings["delay"] = 0.05
    orch.run_orchestrated(business_input, haiku(), max_parallel=3)
    assert settings["max_active"] >= 2


def test_router_failure_falls_back_to_the_full_workflow(scripted_v2, business_input, isolated_run_state):
    calls, _, settings = scripted_v2
    settings["route_error"] = AgentRefusalError("router declined")
    report = orch.run_orchestrated(business_input, haiku())
    assert report.execution_plan.source == "fallback"
    assert set(FULL_WITHOUT_DECK) <= set(calls)


def test_user_mode_skips_the_router_call(scripted_v2, business_input, isolated_run_state):
    calls, _, _ = scripted_v2
    orch.run_orchestrated(business_input, haiku(), mode="focused")
    assert "router" not in calls


def test_a_failure_in_a_parallel_layer_keeps_its_siblings_and_resumes_the_same_plan(
    scripted_v2, business_input, isolated_run_state
):
    calls, _, settings = scripted_v2
    settings["fail_at"] = "financial_assumptions"
    with pytest.raises(AgentRefusalError) as excinfo:
        orch.run_orchestrated(business_input, haiku(), run_id="v2run")
    run_id = excinfo.value.run_id
    state = load_run_state(run_id)
    completed = {r.key for r in state.completed}
    assert "issue_tree" in completed  # its sibling in the same layer finished and was kept
    assert "financial_assumptions" not in completed
    assert state.plan is not None

    calls.clear()
    settings["fail_at"] = None
    settings["decision"] = decision("general_question")  # a different routing must not matter now
    report = orch.run_orchestrated(business_input, haiku(), run_id=run_id)
    assert "router" not in calls and "issue_tree" not in calls
    assert "financial_assumptions" in calls
    assert report.execution_plan.source == "resume"


# --- Stopping a run -------------------------------------------------------


def test_a_stop_requested_before_the_run_starts_makes_no_model_call(scripted_v2, business_input, isolated_run_state):
    calls, _, _ = scripted_v2
    with pytest.raises(orch.RunCancelledError):
        orch.run_orchestrated(business_input, haiku(), should_stop=lambda: True)
    assert calls == []


def test_a_stop_after_the_first_layer_keeps_it_starts_nothing_more_and_resumes(
    scripted_v2, business_input, isolated_run_state
):
    calls, _, _ = scripted_v2
    layers: list[list[str]] = []
    orch_plan = lambda plan: layers.extend(plan.layers)  # noqa: E731
    stop = lambda: bool(layers) and all(key in calls for key in layers[0])  # noqa: E731

    with pytest.raises(orch.RunCancelledError) as excinfo:
        orch.run_orchestrated(business_input, haiku(), run_id="stopme", plan_callback=orch_plan, should_stop=stop)
    first_layer = set(layers[0])
    assert set(calls) - {"router"} == first_layer  # nothing after the first layer started
    assert excinfo.value.cost_usd > 0  # what was spent travels with the stop, for the daily caps
    assert set(excinfo.value.completed) >= first_layer
    state = load_run_state("stopme")
    assert first_layer <= {r.key for r in state.completed}

    calls.clear()
    report = orch.run_orchestrated(business_input, haiku(), run_id="stopme")
    assert not first_layer & set(calls) and "router" not in calls  # paid steps are not paid twice
    assert report.execution_plan.source == "resume"
    assert report.critic is not None


def test_a_stop_inside_a_wide_layer_lets_the_running_step_finish_and_skips_the_queued_ones(
    scripted_v2, business_input, isolated_run_state
):
    calls, _, _ = scripted_v2
    layers: list[list[str]] = []
    wide = lambda: next(layer for layer in layers if len(layer) >= 2)  # noqa: E731
    stop = lambda: bool(layers) and wide()[0] in calls  # noqa: E731

    with pytest.raises(orch.RunCancelledError):
        orch.run_orchestrated(business_input, haiku(), plan_callback=lambda p: layers.extend(p.layers),
                              should_stop=stop, max_parallel=1)
    ran = [key for key in wide() if key in calls]
    assert ran == [wide()[0]]  # the queued siblings never started


def test_a_failure_also_carries_what_the_run_had_spent(scripted_v2, business_input, isolated_run_state):
    _, _, settings = scripted_v2
    settings["fail_at"] = "financial_assumptions"  # fails in a later layer, after paid steps
    with pytest.raises(AgentRefusalError) as excinfo:
        orch.run_orchestrated(business_input, haiku())
    assert excinfo.value.cost_usd > 0 and excinfo.value.run_id


def test_a_failed_call_that_was_paid_for_counts_in_the_runs_spend(
    scripted_v2, business_input, isolated_run_state, monkeypatch
):
    _, _, settings = scripted_v2
    settings["decision"] = decision("general_question")
    failed = AgentRefusalError("declined")
    failed.usage = AgentUsage(model="claude-haiku-5-5", input_tokens=0, output_tokens=1_000_000,
                              cache_creation_input_tokens=0, cache_read_input_tokens=0, latency_seconds=0.0)

    def refuse(*args, **kwargs):
        raise failed

    monkeypatch.setitem(orch.STEP_REGISTRY, "advisor", dataclasses.replace(orch.STEP_REGISTRY["advisor"], runner=refuse))
    with pytest.raises(AgentRefusalError) as excinfo:
        orch.run_orchestrated(business_input, haiku())
    # the router's call plus the refused call's $0.50 of output
    assert excinfo.value.cost_usd == pytest.approx(0.50, abs=0.001)


def test_the_cost_cap_holds_across_parallel_layers(scripted_v2, business_input, isolated_run_state):
    _, _, settings = scripted_v2
    settings["cost"] = 2_000_000  # above 100K input tokens, so Haiku 5.5 bills $0.50/MTok: $1.00 per call
    with pytest.raises(RunBudgetExceededError):
        orch.run_orchestrated(business_input, haiku(max_run_cost_usd=2.5))


def test_data_analyst_receives_the_dataframe(scripted_v2, business_input, isolated_run_state, monkeypatch):
    seen = {}

    def runner(business_input, prior_results, config, dataframe=None):
        seen["df"] = dataframe
        usage = AgentUsage(model=config.model, input_tokens=1, output_tokens=0,
                           cache_creation_input_tokens=0, cache_read_input_tokens=0, latency_seconds=0.0)
        return AgentResult(key="data_analyst", title="", content="", data=V2_FIXTURES["data_analyst"].model_dump()), usage

    monkeypatch.setitem(orch.STEP_REGISTRY, "data_analyst",
                        dataclasses.replace(orch.STEP_REGISTRY["data_analyst"], runner=runner))
    _, _, settings = scripted_v2
    settings["decision"] = decision("data_analysis")
    frame = pd.DataFrame({"segment": ["a", "b"], "value": [1.0, 2.0]})
    report = orch.run_orchestrated(business_input, haiku(), dataframe=frame)
    assert seen["df"] is frame
    assert report.data_insight.headline == "Segment B renews best."


# --- Python-owned numbers in the new agents ----------------------------------


def test_options_are_ranked_by_weighted_score_computed_in_code():
    draft = OptionsEvaluationDraft(
        criteria=[EvaluationCriterion(name="Value", weight_pct=60), EvaluationCriterion(name="Risk", weight_pct=40)],
        options=[
            OptionDraft(option="Launch", scores=[CriterionScore(criterion="Value", score=5),
                                                  CriterionScore(criterion="Risk", score=2)]),
            OptionDraft(option="Do nothing", is_do_nothing=True,
                        scores=[CriterionScore(criterion="Value", score=1), CriterionScore(criterion="Risk", score=5)]),
            OptionDraft(option="Pilot", scores=[CriterionScore(criterion="value", score=4),
                                                 CriterionScore(criterion="Risk", score=4)]),
        ],
    )
    out = score_options(draft)
    assert [o.option for o in out.options] == ["Pilot", "Launch", "Do nothing"]
    assert out.options[0].weighted_score == pytest.approx(4.0)
    assert out.options[1].weighted_score == pytest.approx(3.8)
    assert out.leading_option == "Pilot" and out.margin_over_next == pytest.approx(0.2)
    assert any("sensitive to the weights" in w for w in out.warnings)


def test_option_scoring_clamps_scores_normalises_weights_and_flags_a_missing_baseline():
    draft = OptionsEvaluationDraft(
        criteria=[EvaluationCriterion(name="Value", weight_pct=3), EvaluationCriterion(name="Risk", weight_pct=1)],
        options=[OptionDraft(option="A", scores=[CriterionScore(criterion="Value", score=9)])],
    )
    out = score_options(draft)
    assert out.options[0].scores[0].score == 5
    assert out.criteria[0].weight_pct == pytest.approx(75.0)
    warnings = " ".join(out.warnings)
    assert "clamped" in warnings and "do nothing" in warnings and "no score for 'Risk'" in warnings


def test_data_analyst_falls_back_to_exploration_on_unknown_columns():
    frame = pd.DataFrame({"segment": ["a", "b", "a"], "revenue": [1.0, 2.0, 3.0]})
    result, note = run_choice(
        DataAnalysisChoice(analysis_type="segmentation", segment_column="region", metric_column="revenue"), frame
    )
    assert result.analysis_type == "data_exploration"
    assert "region" in note


def test_data_analyst_runs_segmentation_on_valid_columns():
    frame = pd.DataFrame({"segment": ["a", "b"] * 10, "revenue": [float(i) for i in range(20)]})
    result, note = run_choice(
        DataAnalysisChoice(analysis_type="segmentation", segment_column="segment", metric_column="revenue"), frame
    )
    assert result.analysis_type == "segmentation"
    assert note == ""


# --- Chat follow-ups -----------------------------------------------------------------


def test_a_follow_up_whose_analysis_already_exists_is_answered_by_the_advisor():
    plan = orch.plan_execution(decision("complex_problem"), has_data=False, existing_keys=frozenset(orch.FULL_STEPS))
    assert plan.steps == ["advisor"]
    assert any("earlier analysis" in note for note in plan.notes)


def test_a_fresh_request_never_gets_the_follow_up_fallback():
    plan = orch.plan_execution(decision("problem_solving"), has_data=False)
    assert "advisor" not in plan.steps


def test_a_follow_up_that_needs_a_new_step_runs_only_that_step():
    existing = frozenset(orch.INTENT_DEFAULTS["problem_solving"])
    plan = orch.plan_execution(decision("report_design", wants_slides=True), has_data=False, existing_keys=existing)
    assert plan.steps == ["deck_outline"]


def test_a_revision_rewrites_only_the_documents_the_run_produced(scripted_v2, business_input, isolated_run_state):
    """A low critic score without a deck revises the memo only: it must not
    write a deck nobody asked for."""
    calls, _, settings = scripted_v2
    settings["decision"] = decision("complex_problem")
    low = V2_FIXTURES["critic"].model_copy(update={"overall_score": 2})
    original = V2_FIXTURES["critic"]
    V2_FIXTURES["critic"] = low
    try:
        report = orch.run_orchestrated(business_input, haiku())
    finally:
        V2_FIXTURES["critic"] = original
    assert calls.count("executive_memo") == 2
    assert "deck_outline" not in calls and report.deck_outline is None


# --- The critic's revision comes before the deck ----------------------------


def _low_critic(monkeypatch) -> None:
    monkeypatch.setitem(V2_FIXTURES, "critic", V2_FIXTURES["critic"].model_copy(update={"overall_score": 2}))


def _watch(monkeypatch, key: str, seen: list, revise_to: str | None = None) -> None:
    """Record every call of one step (its context and cache setting); with
    `revise_to`, a call that sees the critic returns a revised memo."""
    spec = orch.STEP_REGISTRY[key]

    def runner(business_input, prior_results, config, **kwargs):
        seen.append({"context": list(prior_results), "cache": config.cache_context})
        result, usage = spec.runner(business_input, prior_results, config, **kwargs)
        if revise_to and any(r.key == "critic" for r in prior_results):
            result = result.model_copy(update={"data": {**result.data, "recommendation": revise_to}})
        return result, usage

    monkeypatch.setitem(orch.STEP_REGISTRY, key, dataclasses.replace(spec, runner=runner))


def test_the_deck_is_written_once_from_the_revised_memo(scripted_v2, business_input, isolated_run_state, monkeypatch):
    calls, _, settings = scripted_v2
    settings["decision"] = decision("complex_problem", wants_slides=True)
    _low_critic(monkeypatch)
    memo_calls: list = []
    deck_calls: list = []
    _watch(monkeypatch, "executive_memo", memo_calls, revise_to="Revised: pilot in two regions.")
    _watch(monkeypatch, "deck_outline", deck_calls)

    report = orch.run_orchestrated(business_input, haiku())

    tail = [key for key in calls if key in ("executive_memo", "critic", "deck_outline")]
    assert tail == ["executive_memo", "critic", "executive_memo", "deck_outline"]
    [deck] = deck_calls
    deck_memo = next(r for r in deck["context"] if r.key == "executive_memo")
    assert deck_memo.data["recommendation"] == "Revised: pilot in two regions."
    assert "critic" in [r.key for r in deck["context"]]  # and the review it must resolve or name
    step_keys = [step.step_key for step in report.usage.steps]
    assert "executive_memo_revision" in step_keys and "deck_outline_revision" not in step_keys
    assert report.executive_memo.recommendation == "Revised: pilot in two regions."
    # The memo the critic reviewed is kept for evaluation, outside the analysis.
    assert report.memo_before_revision.recommendation == "Pilot in one region."
    assert orch.MEMO_DRAFT_KEY not in [r.key for r in report.intermediate_results]


def test_the_revision_starts_with_the_memos_exact_context_and_reads_it_from_cache(
    scripted_v2, business_input, isolated_run_state, monkeypatch
):
    from utils.prompt_loader import render_context_blocks

    _, _, settings = scripted_v2
    settings["decision"] = decision("complex_problem", wants_slides=True)
    _low_critic(monkeypatch)
    memo_calls: list = []
    _watch(monkeypatch, "executive_memo", memo_calls)

    orch.run_orchestrated(business_input, haiku())

    first, revision = memo_calls
    assert first["cache"] and revision["cache"]  # the first call writes the entry the revision reads
    memo_blocks = render_context_blocks(business_input, first["context"])
    revision_blocks = render_context_blocks(business_input, revision["context"])
    assert revision_blocks[: len(memo_blocks)] == memo_blocks
    # then its own draft and the review, and nothing else from the run
    assert [r.key for r in revision["context"][len(first["context"]):]] == ["executive_memo", "critic"]


def test_a_memo_with_no_critic_planned_is_not_cached(scripted_v2, business_input, isolated_run_state, monkeypatch):
    _, _, settings = scripted_v2
    settings["decision"] = decision("problem_solving")
    memo_calls: list = []
    _watch(monkeypatch, "executive_memo", memo_calls)
    orch.run_orchestrated(business_input, haiku())
    [only] = memo_calls
    assert only["cache"] is False


def test_a_passing_review_writes_the_deck_without_a_revision(scripted_v2, business_input, isolated_run_state):
    calls, _, settings = scripted_v2
    settings["decision"] = decision("complex_problem", wants_slides=True)
    report = orch.run_orchestrated(business_input, haiku())  # the fixture critic scores 4 with no gaps
    assert calls.count("executive_memo") == 1 and calls.count("deck_outline") == 1
    assert report.memo_before_revision is None
    assert "executive_memo_revision" not in [step.step_key for step in report.usage.steps]


def test_a_run_that_fails_at_the_deck_resumes_without_revising_again(
    scripted_v2, business_input, isolated_run_state, monkeypatch
):
    calls, _, settings = scripted_v2
    settings["decision"] = decision("complex_problem", wants_slides=True)
    settings["fail_at"] = "deck_outline"
    _low_critic(monkeypatch)
    with pytest.raises(AgentRefusalError) as excinfo:
        orch.run_orchestrated(business_input, haiku(), run_id="deckfail")
    assert calls.count("executive_memo") == 2  # the revision ran and was checkpointed
    state = load_run_state(excinfo.value.run_id)
    assert orch.MEMO_DRAFT_KEY in {r.key for r in state.completed}

    calls.clear()
    settings["fail_at"] = None
    report = orch.run_orchestrated(business_input, haiku(), run_id="deckfail")
    assert calls == ["deck_outline"]
    assert report.memo_before_revision is not None
    assert [step.step_key for step in report.usage.steps].count("executive_memo_revision") == 1


def test_a_stop_after_the_review_happens_before_the_revision_is_paid_for(
    scripted_v2, business_input, isolated_run_state, monkeypatch
):
    calls, _, settings = scripted_v2
    settings["decision"] = decision("complex_problem", wants_slides=True)
    _low_critic(monkeypatch)
    with pytest.raises(orch.RunCancelledError):
        orch.run_orchestrated(business_input, haiku(), run_id="stopreview", should_stop=lambda: "critic" in calls)
    assert calls.count("executive_memo") == 1 and "deck_outline" not in calls

    calls.clear()
    report = orch.run_orchestrated(business_input, haiku(), run_id="stopreview")
    assert calls == ["executive_memo", "deck_outline"]  # the revision, then the deck
    assert report.memo_before_revision is not None


def test_the_advisor_answers_a_follow_up_from_the_threads_memo_and_numbers(scripted_v2, business_input, isolated_run_state):
    calls, contexts, settings = scripted_v2
    settings["decision"] = decision("general_question")
    prior = [AgentResult(key=key, title=key, content="", data=orch_fixture(key)) for key in
             ("problem_framing", "financial_assumptions", "options_evaluation", "executive_memo")]
    orch.run_orchestrated(business_input, haiku(), prior_results=prior)
    assert calls == ["router", "advisor"]
    assert set(contexts["advisor"]) == {"problem_framing", "financial_assumptions", "options_evaluation", "executive_memo"}


def orch_fixture(key: str) -> dict:
    return V2_FIXTURES[key].model_dump()
