"""Session control in the API, offline: visitors see
only their own runs, runs can be stopped, resumed and deleted, history
survives a restart, and spend on the server's key is capped per day.

The orchestrator is replaced with a stand-in that honours `should_stop`, so
no test calls the model."""

from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

import api.main as api
from core.orchestrator import RunCancelledError, RunNeedsInputError
from core.schemas import ExecutionPlan, FinalConsultingReport, RunUsage, StepUsage

PLAN = ExecutionPlan(mode="selective", steps=["problem_framing", "options_evaluation", "executive_memo"],
                     layers=[["problem_framing"], ["options_evaluation"], ["executive_memo"]], source="router")


def _usage(cost: float) -> RunUsage:
    return RunUsage(steps=[StepUsage(step_key="x", step_title="x", model="claude-haiku-5-5", input_tokens=0,
                                     output_tokens=0, cache_creation_input_tokens=0, cache_read_input_tokens=0,
                                     latency_seconds=0.0, cost_usd=cost)])


class StepGate:
    """A stand-in orchestrator that runs PLAN one step at a time, waiting for
    the test to release each step, and checks `should_stop` between steps
    like the real one. It remembers which steps finished per run id, so a
    resume continues where the stop left off."""

    def __init__(self, cost_per_step: float = 0.01) -> None:
        self.release = threading.Semaphore(0)
        self.cost = cost_per_step
        self.finished: dict[str, list[str]] = {}
        self.started: list[str] = []
        self.in_flight = 0
        self.caps: list[float | None] = []  # each attempt's run cap

    def __call__(self, *args, **kwargs):
        self.in_flight += 1
        try:
            return self._run(*args, **kwargs)
        finally:
            self.in_flight -= 1

    def _run(self, input_data, config, *, plan_callback, progress_callback, should_stop, run_id, on_event=None,
             **kwargs):
        self.caps.append(config.max_run_cost_usd)
        done = self.finished.setdefault(run_id, [])
        plan_callback(PLAN)
        for i, key in enumerate(PLAN.steps):
            if key in done:
                continue
            if should_stop():
                exc = RunCancelledError(run_id, list(done))
                exc.cost_usd = self.cost * len(done)
                raise exc
            self.started.append(key)
            assert self.release.acquire(timeout=5), "test never released the step"
            done.append(key)
            if on_event:  # like the real one: the step's cost first, then progress
                on_event({"type": "step_finished", "key": key, "title": key, "seconds": 0.0,
                          "cost_usd": self.cost, "summary": ""})
            progress_callback(key, key, None, len(done), len(PLAN.steps))
        return FinalConsultingReport(business_input=input_data, execution_plan=PLAN, usage=_usage(self.cost * len(done)))


def _wait(client, run_id, statuses=("done", "failed", "cancelled")):
    for _ in range(250):
        body = client.get(f"/api/runs/{run_id}").json()
        if body["status"] in statuses:
            return body
        time.sleep(0.02)
    raise AssertionError(f"run stayed {body['status']}")


def _wait_until(predicate):
    for _ in range(250):
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("condition never held")


@pytest.fixture
def gate(monkeypatch):
    stand_in = StepGate()
    monkeypatch.setattr(api, "run_orchestrated", stand_in)
    yield stand_in
    # No run thread may outlive its test: it would write into the next test's database.
    stand_in.release.release(50)
    _wait_until(lambda: stand_in.in_flight == 0)
    time.sleep(0.05)  # the run's final status write happens just after the stand-in returns


def _start(client, problem="Should we launch a premium tier?", **extra):
    response = client.post("/api/runs", json={"problem": problem, **extra})
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


# --- Visitors ------------------------------------------------------------------------


def test_visitors_only_see_and_touch_their_own_runs(api_client, gate):
    alice = api_client
    bob = TestClient(api.app)  # a second browser: no cookie yet
    run_id = _start(alice)
    gate.release.release(3)
    _wait(alice, run_id)

    assert [r["id"] for r in alice.get("/api/runs").json()] == [run_id]
    assert bob.get("/api/runs").json() == []
    for method, path in (("get", f"/api/runs/{run_id}"), ("get", f"/api/runs/{run_id}/export.md"),
                         ("get", f"/api/runs/{run_id}/export.pdf"),
                         ("post", f"/api/runs/{run_id}/cancel"), ("delete", f"/api/runs/{run_id}"),
                         ("post", f"/api/runs/{run_id}/rerun")):
        kwargs = {"json": {"model": "claude-haiku-5-5"}} if path.endswith("rerun") else {}
        assert getattr(bob, method)(path, **kwargs).status_code == 404, path  # looks missing, not forbidden
    assert bob.post("/api/runs", json={"problem": "Make a deck", "follow_up_of": run_id}).status_code == 404


def test_the_visitor_cookie_is_http_only_and_the_store_keeps_only_its_hash(api_client, gate):
    response = api_client.get("/api/runs")
    cookie = response.headers["set-cookie"]
    assert api.VISITOR_COOKIE in cookie and "HttpOnly" in cookie
    token = api_client.cookies[api.VISITOR_COOKIE]
    run_id = _start(api_client)
    gate.release.release(3)
    _wait(api_client, run_id)
    assert api._runs[run_id].visitor != token and len(api._runs[run_id].visitor) == 64


def test_a_dataset_uploaded_by_one_visitor_cannot_be_used_by_another(api_client, gate):
    csv = b"segment,revenue\na,10\nb,20\n"
    dataset_id = api_client.post("/api/datasets", files={"file": ("s.csv", csv, "text/csv")}).json()["dataset_id"]
    other = TestClient(api.app)
    assert other.post("/api/runs", json={"problem": "Which segment grows?", "dataset_id": dataset_id}).status_code == 404


# --- Stop and resume -----------------------------------------------------------------


def test_stop_finishes_the_current_step_then_resume_continues_without_repeating_it(api_client, gate):
    run_id = _start(api_client)
    _wait_until(lambda: gate.started == ["problem_framing"])

    body = api_client.post(f"/api/runs/{run_id}/cancel").json()
    assert body["stop_requested"] is True and body["status"] == "running"
    gate.release.release()  # the step in flight completes and is kept
    stopped = _wait(api_client, run_id)
    assert stopped["status"] == "cancelled" and stopped["resumable"] is True
    assert stopped["completed"] == ["problem_framing"]
    assert stopped["error"]["kind"] == "cancelled" and "1 of 3" in stopped["error"]["message"]
    assert stopped["cost_usd"] == pytest.approx(0.01)
    events = api_client.get(f"/api/runs/{run_id}/events").text
    assert '"type": "stopping"' in events and '"type": "cancelled"' in events

    assert api_client.post(f"/api/runs/{run_id}/resume", json={}).status_code == 202
    gate.release.release(2)
    done = _wait(api_client, run_id, ("done", "failed"))
    assert done["status"] == "done"
    assert gate.started == ["problem_framing", "options_evaluation", "executive_memo"]  # nothing ran twice
    # A client that reconnects after the resume sees this attempt only, never the old stop.
    events = api_client.get(f"/api/runs/{run_id}/events").text
    assert events.startswith('data: {"type": "resumed"') and '"cancelled"' not in events
    assert '"type": "done"' in events


def test_a_finished_run_cannot_be_stopped_or_resumed(api_client, gate):
    run_id = _start(api_client)
    gate.release.release(3)
    _wait(api_client, run_id)
    assert api_client.post(f"/api/runs/{run_id}/cancel").status_code == 409
    assert api_client.post(f"/api/runs/{run_id}/resume", json={}).status_code == 409


def test_a_run_in_flight_when_the_server_stopped_comes_back_interrupted_and_resumable(api_client, gate, monkeypatch):
    run_id = _start(api_client)
    _wait_until(lambda: gate.started == ["problem_framing"])

    # Simulate a restart: the in-memory state is gone, the database remains.
    stale = api._runs.pop(run_id)
    monkeypatch.setattr(api, "_store", None)
    api._runs.clear()
    body = api_client.get(f"/api/runs/{run_id}").json()
    assert body["status"] == "interrupted" and body["resumable"] is True
    assert "restarted" in body["error"]["message"]

    stale.cancel.set()
    gate.release.release()  # let the orphaned stand-in thread end


# --- Delete --------------------------------------------------------------------------


def test_delete_removes_a_run_its_checkpoint_and_its_history(api_client, gate, monkeypatch):
    removed: list[str] = []
    monkeypatch.setattr(api, "delete_run_state", removed.append)
    run_id = _start(api_client)
    gate.release.release(3)
    _wait(api_client, run_id)

    assert api_client.delete(f"/api/runs/{run_id}").status_code == 204
    assert api_client.get(f"/api/runs/{run_id}").status_code == 404
    assert api_client.get("/api/runs").json() == []
    assert removed == [f"api-{run_id}"]
    monkeypatch.setattr(api, "_store", None)  # and after a restart it stays gone
    api._runs.clear()
    assert api_client.get("/api/runs").json() == []


def test_deleting_a_running_run_stops_it_and_its_spend_still_counts(api_client, gate, monkeypatch):
    monkeypatch.setattr(api, "delete_run_state", lambda _id: None)
    run_id = _start(api_client)
    _wait_until(lambda: gate.started == ["problem_framing"])
    assert api_client.delete(f"/api/runs/{run_id}").status_code == 204
    assert api_client.get("/api/runs").json() == []
    gate.release.release()
    _wait_until(lambda: api._db().server_key_spend_since("2000-01-01") > 0)
    assert gate.started == ["problem_framing"]  # stopped, not run to the end
    assert api._db().server_key_spend_since("2000-01-01") == pytest.approx(0.01)


def test_recorded_examples_cannot_be_deleted(api_client):
    assert api_client.delete("/api/runs/demo:anything").status_code == 404


# --- Spend guard ---------------------------------------------------------------------


def test_the_visitor_daily_cap_blocks_new_runs_on_the_server_key_but_not_on_their_own(api_client, gate, monkeypatch):
    monkeypatch.setenv("MAX_VISITOR_DAILY_COST_USD", "0.02")
    gate.cost = 0.01
    first = _start(api_client)
    gate.release.release(3)
    _wait(api_client, first)  # spends 0.03, over the 0.02 cap

    blocked = api_client.post("/api/runs", json={"problem": "One more question"})
    assert blocked.status_code == 429 and "allowance" in blocked.json()["detail"]
    own_key = api_client.post("/api/runs", json={"problem": "One more question", "api_key": "sk-ant-visitor"})
    assert own_key.status_code == 202
    gate.release.release(3)


def test_a_run_on_the_server_key_gets_at_most_what_is_left_of_the_day(api_client, monkeypatch):
    monkeypatch.setenv("MAX_DAILY_COST_USD", "0.50")
    monkeypatch.setenv("MAX_VISITOR_DAILY_COST_USD", "0")  # disabled
    seen = {}

    def capture(input_data, config, **kwargs):
        seen["cap"] = config.max_run_cost_usd
        return FinalConsultingReport(business_input=input_data, usage=RunUsage())

    monkeypatch.setattr(api, "run_orchestrated", capture)
    run_id = _start(api_client)
    _wait(api_client, run_id)
    assert seen["cap"] == pytest.approx(0.50)


def test_a_visitor_cannot_run_more_than_two_at_once(api_client, gate, monkeypatch):
    # Small runs, so the allowance has room for three: the limit hit is the count.
    monkeypatch.setenv("MAX_RUN_COST_USD", "0.1")
    _start(api_client)
    _start(api_client, "A second question")
    third = api_client.post("/api/runs", json={"problem": "A third question"})
    assert third.status_code == 429 and "in progress" in third.json()["detail"]
    gate.release.release(6)


# A run in progress has written no spend yet, so a guard that reads only the
# database gave every run started together the whole of what was left. These
# pin the reservation: a working run counts at its cap until it ends.


def _caps(monkeypatch, *, run, visitor, day):
    for name, value in (("MAX_RUN_COST_USD", run), ("MAX_VISITOR_DAILY_COST_USD", visitor),
                        ("MAX_DAILY_COST_USD", day)):
        monkeypatch.setenv(name, value)  # explicit, so a developer's .env cannot change the numbers


def test_runs_started_together_share_the_visitors_allowance(api_client, gate, monkeypatch):
    _caps(monkeypatch, run="0.6", visitor="1.0", day="0")
    _start(api_client)
    _start(api_client, "A second question")
    _wait_until(lambda: len(gate.caps) == 2)
    assert sorted(gate.caps) == [pytest.approx(0.4), pytest.approx(0.6)]  # not 0.6 each
    gate.release.release(6)


def test_the_day_cap_holds_for_visitors_running_at_the_same_time(api_client, gate, monkeypatch):
    _caps(monkeypatch, run="10", visitor="0", day="1.0")
    alice, bob = api_client, TestClient(api.app)
    first = _start(alice)  # its cap is the whole day, so it holds all of it
    refused = bob.post("/api/runs", json={"problem": "Should we raise prices?"})
    assert refused.status_code == 429 and "spending limit" in refused.json()["detail"]

    gate.release.release(3)
    _wait(alice, first)
    _wait_until(lambda: not api._executing)  # spent 0.03; the rest of its hold is back
    _start(bob, "Should we raise prices?")
    _wait_until(lambda: len(gate.caps) == 2)
    assert gate.caps[-1] == pytest.approx(0.97)
    gate.release.release(3)


def test_a_run_deleted_while_it_works_holds_its_share_until_it_stops(api_client, gate, monkeypatch):
    _caps(monkeypatch, run="10", visitor="0", day="1.0")
    monkeypatch.setattr(api, "delete_run_state", lambda _id: None)
    run_id = _start(api_client)
    _wait_until(lambda: gate.started == ["problem_framing"])
    assert api_client.delete(f"/api/runs/{run_id}").status_code == 204
    assert api_client.post("/api/runs", json={"problem": "Another question"}).status_code == 429  # still working

    gate.release.release()
    _wait_until(lambda: not api._executing)
    _start(api_client, "Another question")
    _wait_until(lambda: len(gate.caps) == 2)
    assert gate.caps[-1] == pytest.approx(0.99)  # the deleted run's 0.01 still counts
    gate.release.release(3)


def test_a_working_run_shows_and_stores_what_it_has_spent(api_client, gate):
    run_id = _start(api_client)
    gate.release.release()
    _wait_until(lambda: gate.started == ["problem_framing", "options_evaluation"])
    assert api_client.get(f"/api/runs/{run_id}").json()["cost_usd"] == pytest.approx(0.01)
    assert api._db().server_key_spend_since("2000-01-01") == pytest.approx(0.01)  # survives a crash
    gate.release.release(2)


def test_a_resumed_run_gets_at_most_the_run_cap_in_total(api_client, gate, monkeypatch):
    _caps(monkeypatch, run="0.5", visitor="1.0", day="0")
    gate.cost = 0.3
    run_id = _start(api_client)
    _wait_until(lambda: gate.started == ["problem_framing"])
    api_client.post(f"/api/runs/{run_id}/cancel")
    gate.release.release()
    assert _wait(api_client, run_id)["cost_usd"] == pytest.approx(0.3)
    _wait_until(lambda: not api._executing)

    assert api_client.post(f"/api/runs/{run_id}/resume", json={}).status_code == 202
    _wait_until(lambda: len(gate.caps) == 2)
    # 0.7 of the day is left and 0.3 is already in the run: the whole run may
    # reach 0.5, the run cap, not 0.5 + 0.3.
    assert gate.caps == [pytest.approx(0.5), pytest.approx(0.5)]
    gate.release.release(2)


def test_the_routing_call_before_a_pause_still_counts_after_the_answer(api_client, monkeypatch):
    def fake_run(input_data, config, *, plan_callback, preflight_check=False, **kwargs):
        plan_callback(PLAN)
        if preflight_check:
            paused = RunNeedsInputError(PLAN, [], True)
            paused.cost_usd = 0.002  # the router call
            raise paused
        return FinalConsultingReport(business_input=input_data, execution_plan=PLAN, usage=_usage(0.05))

    monkeypatch.setattr(api, "run_orchestrated", fake_run)
    run_id = _start(api_client)
    _wait(api_client, run_id, ("awaiting_input",))
    assert api_client.post(f"/api/runs/{run_id}/answer", json={}).status_code == 202
    assert _wait(api_client, run_id)["cost_usd"] == pytest.approx(0.052)  # was 0.05: routing dropped
    _wait_until(lambda: not api._executing)
    assert api._db().server_key_spend_since("2000-01-01") == pytest.approx(0.052)


# --- Chat threads --------------------------------------------------------------------


class Conversation:
    """A stand-in orchestrator for chat turns: the first turn produces a memo,
    every later turn an advisor answer. It records what each turn was given."""

    def __init__(self) -> None:
        self.seen: list[dict] = []

    def __call__(self, input_data, config, *, prior_results=None, plan_callback=None, progress_callback=None, **kwargs):
        from core.schemas import AdvisorAnswer, AgentResult, ExecutiveMemoDraft  # noqa: F401

        prior = prior_results or []
        self.seen.append({"problem": input_data.problem, "budget": input_data.budget,
                          "prior": [r.key for r in prior]})
        turn = len(self.seen)
        if turn == 1:
            results = [AgentResult(key="problem_framing", title="", content="", data={}),
                       AgentResult(key="executive_memo", title="", content="", data={})]
            return FinalConsultingReport(business_input=input_data, usage=_usage(0.01), intermediate_results=results,
                                         advisor_answer=None)
        answer = AdvisorAnswer(answer=f"Answer to turn {turn}.")
        results = [*prior, AgentResult(key="advisor", title="", content="", data=answer.model_dump())]
        return FinalConsultingReport(business_input=input_data, usage=_usage(0.001), intermediate_results=results,
                                     advisor_answer=answer)


@pytest.fixture
def conversation(monkeypatch):
    stand_in = Conversation()
    monkeypatch.setattr(api, "run_orchestrated", stand_in)
    return stand_in


def test_a_follow_up_carries_the_brief_the_conversation_and_the_analysis(api_client, conversation):
    first = _start(api_client, "Should we launch a premium tier?", budget="USD 2M")
    _wait(api_client, first, ("done", "failed"))
    second = _start(api_client, "Why not a full launch?", thread_id=first)
    _wait(api_client, second, ("done", "failed"))
    third = _start(api_client, "What are the main risks?", thread_id=first)
    _wait(api_client, third, ("done", "failed"))

    turn2, turn3 = conversation.seen[1], conversation.seen[2]
    assert turn2["budget"] == "USD 2M"  # the brief's fields carry over
    assert turn2["problem"].startswith("Follow-up question: Why not a full launch?")
    assert "- Client: Should we launch a premium tier?" in turn2["problem"]
    assert sorted(turn2["prior"]) == ["executive_memo", "problem_framing"]
    assert "advisor" not in turn3["prior"]  # an earlier direct answer never stands in for this one
    assert "- Consultant: Answer to turn 2." in turn3["problem"]

    thread = api_client.get(f"/api/threads/{first}").json()
    assert [r["message"] for r in thread["runs"]] == [
        "Should we launch a premium tier?", "Why not a full launch?", "What are the main risks?"]
    assert thread["turns"] == 3 and thread["cost_usd"] == pytest.approx(0.012)
    listed = api_client.get("/api/threads").json()
    assert [t["id"] for t in listed] == [first] and listed[0]["title"] == "Should we launch a premium tier?"


def test_turns_created_in_the_same_clock_tick_keep_their_order():
    # On Windows the clock ticks about once a millisecond; turns sent within
    # one tick used to share a timestamp and sort by their random ids.
    stamps = [api._creation_time() for _ in range(200)]
    assert stamps == sorted(set(stamps))  # distinct and increasing


def test_a_chat_reply_is_part_of_the_conversation_but_never_prior_analysis(api_client, monkeypatch):
    from core.schemas import AgentResult, ConversationReply

    seen: list[dict] = []

    def stand_in(input_data, config, *, prior_results=None, **kwargs):
        seen.append({"problem": input_data.problem, "prior": [r.key for r in prior_results or []]})
        reply = ConversationReply(reply="Hello! What decision are you working on?")
        results = [AgentResult(key="conversation", title="", content="", data=reply.model_dump())]
        return FinalConsultingReport(business_input=input_data, usage=_usage(0.0005),
                                     intermediate_results=results, conversation_reply=reply)

    monkeypatch.setattr(api, "run_orchestrated", stand_in)
    first = _start(api_client, "Hi there")
    _wait(api_client, first, ("done", "failed"))
    second = _start(api_client, "Thanks!", thread_id=first)
    _wait(api_client, second, ("done", "failed"))

    assert seen[1]["prior"] == []
    assert "- Consultant: Hello! What decision are you working on?" in seen[1]["problem"]
    exported = api_client.get(f"/api/runs/{first}/export.md")
    assert exported.status_code == 200 and exported.text.strip() == "Hello! What decision are you working on?"
    assert api_client.get(f"/api/runs/{first}/export.pdf").status_code == 409  # a reply is not a report


def test_a_thread_takes_one_message_at_a_time(api_client, gate):
    first = _start(api_client)
    blocked = api_client.post("/api/runs", json={"problem": "And the risks?", "thread_id": first})
    assert blocked.status_code == 409


def test_another_visitors_thread_cannot_be_read_continued_or_deleted(api_client, conversation):
    first = _start(api_client, "Should we launch a premium tier?")
    _wait(api_client, first, ("done", "failed"))
    other = TestClient(api.app)
    assert other.get(f"/api/threads/{first}").status_code == 404
    assert other.post("/api/runs", json={"problem": "Tell me the memo", "thread_id": first}).status_code == 404
    assert other.delete(f"/api/threads/{first}").status_code == 404
    assert other.get("/api/threads").json() == []


def test_deleting_a_thread_removes_every_turn(api_client, conversation, monkeypatch):
    monkeypatch.setattr(api, "delete_run_state", lambda _id: None)
    first = _start(api_client, "Should we launch a premium tier?")
    _wait(api_client, first, ("done", "failed"))
    second = _start(api_client, "Why?", thread_id=first)
    _wait(api_client, second, ("done", "failed"))
    assert api_client.delete(f"/api/threads/{first}").status_code == 204
    assert api_client.get("/api/threads").json() == [] and api_client.get("/api/runs").json() == []


def test_running_a_follow_up_on_another_model_stays_in_its_thread(api_client, conversation):
    first = _start(api_client, "Should we launch a premium tier?")
    _wait(api_client, first, ("done", "failed"))
    second = _start(api_client, "Why not a full launch?", thread_id=first)
    _wait(api_client, second, ("done", "failed"))
    again = api_client.post(f"/api/runs/{second}/rerun", json={"model": "claude-sonnet-5-5"}).json()["run_id"]
    _wait(api_client, again, ("done", "failed"))
    detail = api_client.get(f"/api/runs/{again}").json()
    assert detail["thread_id"] == first and detail["message"] == "Why not a full launch?"
    assert detail["model"] == "claude-sonnet-5-5"
