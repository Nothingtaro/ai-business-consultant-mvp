"""Phase 0 harness guards (HARNESS_ENGINEERING_PLAN.md): resume integrity (F1),
the per-run cost cap (F2), and checkpoint durability and retention (F8, F9).

Every test here runs offline against scripted agents; nothing calls the API.
"""

from __future__ import annotations

import dataclasses
import os
import shutil
import time
from pathlib import Path

import pytest

import core.workflow as workflow_module
from core.config import AppConfig
from core.manifest import build_manifest, resume_mismatches
from core.run_state import (
    RunState,
    load_run_state,
    purge_stale_run_states,
    save_run_state,
    state_path,
)
from core.schemas import AgentResult, CriticOutput, ExecutiveMemoOutput, DeckOutlineOutput, RunUsage
from core.workflow import (
    WORKFLOW_STEPS,
    ResumeMismatchError,
    checkpoint_mismatches,
    run_consulting_workflow,
)
from tests.test_workflow_smoke import FIXTURES, business_input, isolated_run_state  # noqa: F401
from utils.llm_client import AgentUsage, RunBudgetExceededError

# 200K input tokens on Opus 5 ($5/MTok) is exactly $1.00 per step.
ONE_DOLLAR = {"input_tokens": 200_000, "output_tokens": 0}


def _usage(model: str, input_tokens: int = 10, output_tokens: int = 10) -> AgentUsage:
    return AgentUsage(
        model=model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_creation_input_tokens=0,
        cache_read_input_tokens=0,
        latency_seconds=0.0,
    )


@pytest.fixture
def scripted(monkeypatch):
    """Scripted agents that record every call. `fail_once_at` makes one step
    raise the first time it runs; `cost` sets what each call reports."""
    calls: list[dict] = []
    settings = {"fail_once_at": None, "failed": False, "cost": {}, "critic": FIXTURES["critic"]}

    def make_runner(step):
        def runner(business_input, prior_results, config):
            calls.append(
                {
                    "key": step.key,
                    "problem": business_input.problem,
                    "model": config.model,
                    "budget_remaining": config.run_budget_remaining_usd,
                }
            )
            if step.key == settings["fail_once_at"] and not settings["failed"]:
                settings["failed"] = True
                raise RuntimeError("simulated failure")
            parsed = settings["critic"] if step.key == "critic" else FIXTURES[step.key]
            result = AgentResult(key=step.key, title=step.title, content="", data=parsed.model_dump())
            return result, _usage(config.model, **settings["cost"])

        return runner

    monkeypatch.setattr(
        workflow_module,
        "WORKFLOW_STEPS",
        [dataclasses.replace(step, runner=make_runner(step)) for step in WORKFLOW_STEPS],
    )

    def make_revision_runner(step_key: str, parsed):
        def runner(business_input, prior_results, config):
            calls.append({"key": f"{step_key}_revision", "problem": business_input.problem, "model": config.model})
            return AgentResult(key=step_key, title=step_key, content="", data=parsed.model_dump()), _usage(config.model)

        return runner

    monkeypatch.setattr(
        workflow_module,
        "_REVISION_TARGETS",
        (
            ("executive_memo", "Executive Memo (revised)",
             make_revision_runner("executive_memo", ExecutiveMemoOutput(recommendation="Revised.", financial_implications="Revised."))),
            ("deck_outline", "Executive Deck Storyline (revised)",
             make_revision_runner("deck_outline", DeckOutlineOutput(governing_thought="Revised."))),
        ),
    )
    return calls, settings


def opus(**overrides) -> AppConfig:
    return AppConfig(api_key="sk-ant-test", model="claude-opus-5", **overrides)


# --- F1: a checkpoint is only resumed by the run that wrote it ---------------


def test_resume_with_a_different_business_input_is_refused(scripted, business_input, isolated_run_state):
    calls, settings = scripted
    settings["fail_once_at"] = WORKFLOW_STEPS[4].key
    with pytest.raises(RuntimeError):
        run_consulting_workflow(business_input, opus(), run_id="r1")

    other = business_input.model_copy(update={"problem": "A different problem about hotels"})
    calls.clear()
    with pytest.raises(ResumeMismatchError) as excinfo:
        run_consulting_workflow(other, opus(), run_id="r1")

    assert excinfo.value.mismatches == ["input_hash"]
    assert excinfo.value.run_id == "r1"
    # Refused before any agent ran, and the original checkpoint is untouched.
    assert calls == []
    state = load_run_state("r1")
    assert state is not None and len(state.completed) == 4
    assert state.business_input.problem == business_input.problem


def test_resume_with_a_different_model_is_refused(scripted, business_input, isolated_run_state):
    calls, settings = scripted
    settings["fail_once_at"] = WORKFLOW_STEPS[4].key
    with pytest.raises(RuntimeError):
        run_consulting_workflow(business_input, opus(), run_id="r1")

    with pytest.raises(ResumeMismatchError) as excinfo:
        run_consulting_workflow(business_input, opus().with_model("claude-sonnet-5"), run_id="r1")
    assert excinfo.value.mismatches == ["model"]


def test_resume_with_the_same_inputs_still_resumes(scripted, business_input, isolated_run_state):
    calls, settings = scripted
    settings["fail_once_at"] = WORKFLOW_STEPS[4].key
    with pytest.raises(RuntimeError):
        run_consulting_workflow(business_input, opus(), run_id="r1")
    assert checkpoint_mismatches("r1", business_input, opus()) == []

    calls.clear()
    report = run_consulting_workflow(business_input, opus(), run_id="r1")

    # Only the failed step and the ones after it ran again.
    assert [call["key"] for call in calls] == [step.key for step in WORKFLOW_STEPS[4:]]
    assert len(report.intermediate_results) == len(WORKFLOW_STEPS)
    assert load_run_state("r1") is None


def test_a_checkpoint_without_a_manifest_is_not_resumed(scripted, business_input, isolated_run_state):
    """Checkpoints written before manifests existed carry nothing to compare,
    so resuming one would be the unchecked behavior F1 removed."""
    legacy = RunState(
        run_id="legacy",
        business_input=business_input,
        data_profile=None,
        analysis_results=[],
        completed=[],
        usage=RunUsage(),
        manifest=None,
    )
    save_run_state(legacy)
    assert checkpoint_mismatches("legacy", business_input, opus()) == ["manifest_missing"]
    with pytest.raises(ResumeMismatchError):
        run_consulting_workflow(business_input, opus(), run_id="legacy")


def test_checkpoint_mismatches_is_none_without_a_checkpoint(business_input, isolated_run_state):
    assert checkpoint_mismatches("never-saved", business_input, opus()) is None


def test_a_prompt_edit_changes_the_manifest(business_input, tmp_path):
    prompts = tmp_path / "prompts"
    shutil.copytree(Path("prompts"), prompts)
    config = opus(prompts_dir=prompts)
    before = build_manifest(config, business_input)

    (prompts / "critic.md").write_text("edited", encoding="utf-8")
    after = build_manifest(config, business_input)

    assert resume_mismatches(before, after) == ["prompts_hash"]


def test_settings_that_do_not_change_step_output_do_not_block_resume(business_input):
    before = build_manifest(opus(), business_input)
    after = build_manifest(opus(max_tokens=32000, enable_fallbacks=False), business_input)
    assert resume_mismatches(before, after) == []


# --- F2: every run has a cost cap, and a resume cannot spend a second one ----


def test_the_run_stops_at_its_cost_cap_with_completed_steps_checkpointed(
    scripted, business_input, isolated_run_state
):
    calls, settings = scripted
    settings["cost"] = ONE_DOLLAR

    with pytest.raises(RunBudgetExceededError) as excinfo:
        run_consulting_workflow(business_input, opus(max_run_cost_usd=3.5), run_id="capped")

    # Steps 1-4 started with $0-$3 spent, all under $3.50; step 5 never ran.
    assert [call["key"] for call in calls] == [step.key for step in WORKFLOW_STEPS[:4]]
    assert excinfo.value.run_id == "capped"
    assert excinfo.value.spent_usd == pytest.approx(4.0)
    assert excinfo.value.cap_usd == 3.5
    state = load_run_state("capped")
    assert state is not None and len(state.completed) == 4


def test_each_step_is_told_how_much_of_the_cap_is_left(scripted, business_input, isolated_run_state):
    calls, settings = scripted
    settings["cost"] = ONE_DOLLAR
    run_consulting_workflow(business_input, opus(max_run_cost_usd=100.0))
    remaining = [call["budget_remaining"] for call in calls[:3]]
    assert remaining == pytest.approx([100.0, 99.0, 98.0])


def test_a_resumed_run_counts_what_it_already_spent(scripted, business_input, isolated_run_state):
    calls, settings = scripted
    settings["cost"] = ONE_DOLLAR
    with pytest.raises(RunBudgetExceededError):
        run_consulting_workflow(business_input, opus(max_run_cost_usd=3.5), run_id="capped")

    # Same cap: still over it, so nothing runs.
    calls.clear()
    with pytest.raises(RunBudgetExceededError):
        run_consulting_workflow(business_input, opus(max_run_cost_usd=3.5), run_id="capped")
    assert calls == []

    # Raised cap (a setting, not part of the manifest): resumes and finishes.
    report = run_consulting_workflow(business_input, opus(max_run_cost_usd=100.0), run_id="capped")
    assert [call["key"] for call in calls] == [step.key for step in WORKFLOW_STEPS[4:]]
    assert report.usage.cost_usd == pytest.approx(len(WORKFLOW_STEPS) * 1.0)


def test_no_cap_means_no_budget_on_steps(scripted, business_input, isolated_run_state):
    calls, _ = scripted
    run_consulting_workflow(business_input, opus(max_run_cost_usd=None))
    assert all(call["budget_remaining"] is None for call in calls)


def test_a_run_makes_at_most_fourteen_model_calls(scripted, business_input, isolated_run_state):
    """The call count is bounded by the pipeline's shape: 12 steps plus at
    most one revision each of the memo and deck."""
    calls, settings = scripted
    settings["critic"] = CriticOutput(overall_score=1, critical_gaps=["Everything."], final_verdict="No.")
    run_consulting_workflow(business_input, opus())
    assert len(calls) == len(WORKFLOW_STEPS) + 2 == 14


# --- F8 / F9: checkpoints are written atomically and do not linger ----------


def _state(run_id: str, business_input) -> RunState:
    return RunState(
        run_id=run_id,
        business_input=business_input,
        data_profile=None,
        analysis_results=[],
        completed=[],
        usage=RunUsage(),
        manifest=build_manifest(opus(), business_input),
    )


def test_checkpoint_write_leaves_no_temp_file_and_round_trips(business_input, tmp_path):
    save_run_state(_state("atomic", business_input), directory=tmp_path)
    assert [path.name for path in tmp_path.iterdir()] == ["atomic.json"]
    loaded = load_run_state("atomic", directory=tmp_path)
    assert loaded is not None and loaded.manifest is not None


def test_a_crash_mid_write_keeps_the_previous_checkpoint(business_input, tmp_path, monkeypatch):
    save_run_state(_state("crash", business_input), directory=tmp_path)

    def boom(*args, **kwargs):
        raise OSError("disk went away")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        save_run_state(_state("crash", business_input), directory=tmp_path)

    assert load_run_state("crash", directory=tmp_path) is not None


def test_purge_removes_only_stale_checkpoints(business_input, tmp_path):
    save_run_state(_state("old", business_input), directory=tmp_path)
    save_run_state(_state("new", business_input), directory=tmp_path)
    orphan = tmp_path / "half.json.tmp"
    orphan.write_text("{", encoding="utf-8")

    ten_days_ago = time.time() - 10 * 86_400
    for path in (state_path("old", tmp_path), orphan):
        os.utime(path, (ten_days_ago, ten_days_ago))

    removed = purge_stale_run_states(max_age_days=7, directory=tmp_path)

    assert removed == 2
    assert sorted(path.name for path in tmp_path.iterdir()) == ["new.json"]


def test_purge_tolerates_a_missing_directory(tmp_path):
    assert purge_stale_run_states(directory=tmp_path / "does-not-exist") == 0
