"""Asking before an expensive run (pre-flight questions and plan approval),
steering a run while it works, and the activity events the UI timeline is
drawn from. Offline: the router and agents are scripted."""

from __future__ import annotations

import dataclasses
import time

import pytest

import api.main as api
import core.orchestrator as orch
from core.orchestrator import RunNeedsInputError, preflight
from core.schemas import AgentResult, Clarification, ClarifyingQuestion, ExecutionPlan, FinalConsultingReport, RunUsage
from core.step_summary import step_summary
from tests.test_llm_client import FakeClient, FakeResponse, Sample
from tests.test_llm_client import config as llm_config
from tests.test_orchestrator import V2_FIXTURES, decision, haiku, scripted_v2  # noqa: F401
from tests.test_workflow_smoke import business_input, isolated_run_state  # noqa: F401
from utils.llm_client import call_agent


def asking(intent="problem_solving", n=1, **overrides):
    questions = [ClarifyingQuestion(question=f"  Question {i}? ", options=["A", "B", "A", "C", "D", "E"], why="w")
                 for i in range(n)]
    return decision(intent, clarification=Clarification(questions=questions), **overrides)


# --- preflight(): what to ask, decided in code -------------------------------------------


def test_questions_are_capped_cleaned_and_deduplicated():
    plan = orch.plan_execution(asking(n=5), has_data=False)
    questions, approval = preflight(plan, allow_questions=True)
    assert len(questions) == orch.MAX_QUESTIONS
    assert questions[0].question == "Question 0?"
    assert questions[0].options == ["A", "B", "C", "D"]
    assert approval is False  # a focused plan needs no go-ahead


def test_no_questions_on_a_quick_answer_or_a_follow_up():
    quick = orch.plan_execution(asking("general_question"), has_data=False)
    assert preflight(quick, allow_questions=True) == ([], False)
    focused = orch.plan_execution(asking(), has_data=False)
    assert preflight(focused, allow_questions=False) == ([], False)


def test_a_full_engagement_needs_the_users_go_ahead():
    plan = orch.plan_execution(decision("complex_problem"), has_data=False)
    assert preflight(plan, allow_questions=True) == ([], True)


# --- The orchestrator pauses before any agent, then continues without re-routing ----------


def test_a_run_with_questions_pauses_after_routing(scripted_v2, business_input, isolated_run_state):
    calls, _, settings = scripted_v2
    settings["decision"] = asking()
    with pytest.raises(RunNeedsInputError) as excinfo:
        orch.run_orchestrated(business_input, haiku(), preflight_check=True)
    assert calls == ["router"]  # only the routing call was paid for
    assert excinfo.value.questions and excinfo.value.cost_usd > 0


def test_continuing_with_the_decision_skips_the_router(scripted_v2, business_input, isolated_run_state):
    calls, _, _ = scripted_v2
    report = orch.run_orchestrated(business_input, haiku(), decision=asking(), preflight_check=False)
    assert "router" not in calls
    assert report.executive_memo is not None


def test_without_the_preflight_flag_nothing_pauses(scripted_v2, business_input, isolated_run_state):
    calls, _, settings = scripted_v2
    settings["decision"] = asking()
    orch.run_orchestrated(business_input, haiku())
    assert "problem_framing" in calls


# --- Steering and timeline events -----------------------------------------------------


def test_steering_reaches_only_the_steps_that_start_after_it(business_input, isolated_run_state, monkeypatch):
    direction: list[str] = []
    seen: dict[str, tuple[str, ...]] = {}

    def make(key):
        def runner(business_input, prior_results, config, **kwargs):
            seen[key] = config.steering
            if key == "problem_framing":
                direction.append("Focus on B2B customers only")  # the user types while step 1 runs
            usage = orch.AgentUsage(model=config.model, input_tokens=1, output_tokens=1,
                                    cache_creation_input_tokens=0, cache_read_input_tokens=0, latency_seconds=0.5)
            return AgentResult(key=key, title=key, content="", data=V2_FIXTURES[key].model_dump()), usage
        return runner

    monkeypatch.setattr(orch, "STEP_REGISTRY", {
        key: dataclasses.replace(spec, runner=make(key)) for key, spec in orch.STEP_REGISTRY.items()
    })
    events: list[dict] = []
    orch.run_orchestrated(business_input, haiku(), mode="focused", steering=lambda: list(direction), on_event=events.append)

    assert seen["problem_framing"] == ()
    assert seen["executive_memo"] == ("Focus on B2B customers only",)
    started = [e for e in events if e["type"] == "step_started"]
    assert started[0]["key"] == "problem_framing" and started[0]["steered"] == 0
    assert all(e["steered"] == 1 for e in started[1:])
    finished = {e["key"]: e for e in events if e["type"] == "step_finished"}
    assert finished["problem_framing"]["summary"] and finished["problem_framing"]["seconds"] == 0.5


def test_the_steering_block_goes_after_the_agents_instructions():
    client = FakeClient(FakeResponse(parsed_output=Sample(answer="x")))
    call_agent("sys", ["brief"], "Do the task.", Sample, config=llm_config(steering=("Use THB, not USD",)), client=client)
    last = client.messages.last_request["messages"][0]["content"][-1]["text"]
    assert last.startswith("Do the task.") and "Direction from the client" in last and "Use THB, not USD" in last


def test_every_step_gets_a_one_line_summary_from_its_output():
    for key, fixture in V2_FIXTURES.items():
        text = step_summary(AgentResult(key=key, title=key, content="", data=fixture.model_dump()))
        assert len(text) <= 161, key
    revised = step_summary(AgentResult(key="executive_memo_revision", title="", content="",
                                       data=V2_FIXTURES["executive_memo"].model_dump()))
    assert revised and revised.split()[0] in V2_FIXTURES["executive_memo"].recommendation
    assert step_summary(None) == "" and step_summary(AgentResult(key="critic", title="", content="", data={})) == ""


# --- API: awaiting_input, answer, steer -----------------------------------------------------


def _wait(client, run_id, statuses):
    for _ in range(200):
        body = client.get(f"/api/runs/{run_id}").json()
        if body["status"] in statuses:
            return body
        time.sleep(0.02)
    raise AssertionError(f"run did not reach {statuses}")


def test_a_run_waits_for_answers_then_continues_with_them(api_client, monkeypatch):
    calls: list[dict] = []
    routed = asking("complex_problem")

    def fake_run(input_data, config, *, plan_callback, preflight_check=False, decision=None, **kwargs):
        calls.append({"problem": input_data.problem, "decision": decision, "preflight": preflight_check})
        plan = orch.plan_execution(decision or routed, has_data=False)
        plan_callback(plan)
        if preflight_check:
            questions, approval = preflight(plan, allow_questions=kwargs["allow_questions"])
            raise RunNeedsInputError(plan, questions, approval)
        return FinalConsultingReport(business_input=input_data, execution_plan=plan, usage=RunUsage())

    monkeypatch.setattr(api, "run_orchestrated", fake_run)
    run_id = api_client.post("/api/runs", json={"problem": "Should we launch in Vietnam?"}).json()["run_id"]
    body = _wait(api_client, run_id, ("awaiting_input",))
    assert body["pending"]["questions"][0]["options"] == ["A", "B", "C", "D"]
    assert body["pending"]["needs_approval"] is True and "decision" not in body["pending"]
    assert any(e["type"] == "needs_input" for e in body["events"])

    answered = api_client.post(f"/api/runs/{run_id}/answer",
                               json={"answers": [{"question": "Question 0?", "answer": "B"}], "note": "Budget is fixed"})
    assert answered.status_code == 202
    body = _wait(api_client, run_id, ("done", "failed"))
    assert body["status"] == "done"
    second = calls[-1]
    assert second["preflight"] is False and second["decision"] == routed  # not routed again
    assert "Question 0? B" in second["problem"] and "Budget is fixed" in second["problem"]
    assert api_client.post(f"/api/runs/{run_id}/answer", json={}).status_code == 409


def test_choosing_focused_drops_the_routed_full_plan(api_client, monkeypatch):
    seen: list = []

    def fake_run(input_data, config, *, mode="auto", preflight_check=False, decision=None, plan_callback, **kwargs):
        seen.append((mode, decision))
        plan = orch.plan_execution(None, has_data=False, user_mode=mode)
        plan_callback(plan)
        if preflight_check:
            raise RunNeedsInputError(orch.plan_execution(asking("complex_problem"), has_data=False), [], True)
        return FinalConsultingReport(business_input=input_data, execution_plan=plan, usage=RunUsage())

    monkeypatch.setattr(api, "run_orchestrated", fake_run)
    run_id = api_client.post("/api/runs", json={"problem": "Big launch decision"}).json()["run_id"]
    _wait(api_client, run_id, ("awaiting_input",))
    api_client.post(f"/api/runs/{run_id}/answer", json={"focused": True})
    _wait(api_client, run_id, ("done",))
    assert seen[-1] == ("focused", None)


def test_skip_preflight_and_follow_ups_never_ask(api_client, monkeypatch):
    flags: list[tuple[bool, bool]] = []

    def fake_run(input_data, config, *, preflight_check=False, allow_questions=True, plan_callback, **kwargs):
        flags.append((preflight_check, allow_questions))
        return _instant(input_data, plan_callback)

    monkeypatch.setattr(api, "run_orchestrated", fake_run)
    first = api_client.post("/api/runs", json={"problem": "Question one", "skip_preflight": True}).json()["run_id"]
    _wait(api_client, first, ("done",))
    follow = api_client.post("/api/runs", json={"problem": "And then?", "thread_id": first}).json()["run_id"]
    _wait(api_client, follow, ("done",))
    assert flags == [(False, True), (True, False)]  # a follow-up may still need approval, never questions


def _instant(input_data, plan_callback):
    plan = ExecutionPlan(mode="single", steps=["advisor"], layers=[["advisor"]], source="router")
    plan_callback(plan)
    return FinalConsultingReport(business_input=input_data, execution_plan=plan, usage=RunUsage())


def test_steering_a_running_run(api_client, monkeypatch):
    received: list[list[str]] = []

    def fake_run(input_data, config, *, steering, plan_callback, **kwargs):
        for _ in range(200):
            if steering():
                break
            time.sleep(0.01)
        received.append(steering())
        return _instant(input_data, plan_callback)

    monkeypatch.setattr(api, "run_orchestrated", fake_run)
    run_id = api_client.post("/api/runs", json={"problem": "Long one", "mode": "focused"}).json()["run_id"]
    assert api_client.post(f"/api/runs/{run_id}/steer", json={"message": "  Focus   on B2B  "}).status_code == 202
    body = _wait(api_client, run_id, ("done",))
    assert received == [["Focus on B2B"]]
    assert body["steering"][0]["message"] == "Focus on B2B"
    assert api_client.post(f"/api/runs/{run_id}/steer", json={"message": "too late"}).status_code == 409


def test_steering_is_capped_per_run(api_client, monkeypatch):
    monkeypatch.setattr(api, "MAX_STEERING_MESSAGES", 1)

    def fake_run(input_data, config, *, should_stop, plan_callback, **kwargs):
        while not should_stop():
            time.sleep(0.01)
        raise orch.RunCancelledError("x", [])

    monkeypatch.setattr(api, "run_orchestrated", fake_run)
    run_id = api_client.post("/api/runs", json={"problem": "Long one", "mode": "focused"}).json()["run_id"]
    assert api_client.post(f"/api/runs/{run_id}/steer", json={"message": "first"}).status_code == 202
    assert api_client.post(f"/api/runs/{run_id}/steer", json={"message": "second"}).status_code == 429
    api_client.post(f"/api/runs/{run_id}/cancel")
    _wait(api_client, run_id, ("cancelled",))
