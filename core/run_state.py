"""Persist workflow progress so a late failure doesn't lose completed, paid-for steps.

Fixes audit finding C2: `run_consulting_workflow` used to raise straight through
any `AgentCallError`, discarding every already-completed `AgentResult` in the
process. A refusal or truncation at step 11 of 12 cost the entire run. This
module gives `core/workflow.py` somewhere to write each step's result as soon
as it completes, and something to read back from on the next attempt.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterable
from pathlib import Path
from uuid import uuid4

from pydantic import ValidationError

from core.manifest import RunManifest
from core.schemas import AgentResult, AnalysisResult, BusinessProblemInput, DataProfile, ExecutionPlan, RunUsage

RUN_STATE_DIR = Path("logs/run_state")

# Checkpoints hold the business brief and any uploaded data profile, so an
# abandoned one is user data left on the server, not just clutter. See
# HARNESS_ENGINEERING_PLAN.md finding F9.
DEFAULT_RETENTION_DAYS = 7.0


class RunState:
    """Everything needed to resume a workflow run from its last completed step."""

    def __init__(
        self,
        run_id: str,
        business_input: BusinessProblemInput,
        data_profile: DataProfile | None,
        analysis_results: list[AnalysisResult],
        completed: list[AgentResult],
        usage: RunUsage,
        manifest: RunManifest | None = None,
        plan: ExecutionPlan | None = None,
    ) -> None:
        self.run_id = run_id
        self.business_input = business_input
        self.data_profile = data_profile
        self.analysis_results = analysis_results
        self.completed = completed
        self.usage = usage
        # What this run was made of; resume refuses a checkpoint whose
        # manifest differs from the caller's. See core/manifest.py.
        self.manifest = manifest
        # v2 orchestration only: the plan this run is executing, so a resume
        # finishes the same plan instead of routing the request again.
        self.plan = plan

    @property
    def completed_keys(self) -> set[str]:
        return {result.key for result in self.completed}

    def to_dict(self) -> dict:
        return {
            "run_id": self.run_id,
            "business_input": self.business_input.model_dump(mode="json"),
            "data_profile": self.data_profile.model_dump(mode="json") if self.data_profile else None,
            "analysis_results": [item.model_dump(mode="json") for item in self.analysis_results],
            "completed": [item.model_dump(mode="json") for item in self.completed],
            "usage": self.usage.model_dump(mode="json"),
            "manifest": self.manifest.model_dump(mode="json") if self.manifest else None,
            "plan": self.plan.model_dump(mode="json") if self.plan else None,
        }

    @classmethod
    def from_dict(cls, payload: dict) -> "RunState":
        return cls(
            run_id=payload["run_id"],
            business_input=BusinessProblemInput.model_validate(payload["business_input"]),
            data_profile=(
                DataProfile.model_validate(payload["data_profile"]) if payload.get("data_profile") else None
            ),
            analysis_results=[
                AnalysisResult.model_validate(item) for item in payload.get("analysis_results", [])
            ],
            completed=[AgentResult.model_validate(item) for item in payload.get("completed", [])],
            usage=RunUsage.model_validate(payload.get("usage") or {"steps": []}),
            manifest=RunManifest.model_validate(payload["manifest"]) if payload.get("manifest") else None,
            plan=ExecutionPlan.model_validate(payload["plan"]) if payload.get("plan") else None,
        )


def new_run_id() -> str:
    return uuid4().hex[:12]


def state_path(run_id: str, directory: Path | None = None) -> Path:
    # Resolved from the module attribute at call time, not bound as a default
    # value at import time, so tests can redirect storage by monkeypatching
    # `core.run_state.RUN_STATE_DIR` instead of threading a directory argument
    # through every caller.
    return (directory or RUN_STATE_DIR) / f"{run_id}.json"


def save_run_state(state: RunState, directory: Path | None = None) -> Path:
    target_dir = directory or RUN_STATE_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    path = state_path(state.run_id, target_dir)
    # Write-then-rename: a process killed mid-write leaves the previous
    # checkpoint intact instead of a truncated file that load_run_state would
    # read as "no checkpoint" and silently re-bill from step one (F8).
    tmp_path = path.with_name(path.name + ".tmp")
    tmp_path.write_text(json.dumps(state.to_dict(), indent=2), encoding="utf-8")
    os.replace(tmp_path, path)
    return path


def load_run_state(run_id: str, directory: Path | None = None) -> RunState | None:
    """Return the saved state, or `None` if there is none or it fails to parse.

    A stale or corrupt state file is a missing resume, not a crash: the caller
    falls back to starting the run from step one.
    """
    path = state_path(run_id, directory)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return RunState.from_dict(payload)
    except (json.JSONDecodeError, KeyError, ValueError, ValidationError):
        return None


def delete_run_state(run_id: str, directory: Path | None = None) -> None:
    state_path(run_id, directory).unlink(missing_ok=True)


def purge_stale_run_states(
    max_age_days: float = DEFAULT_RETENTION_DAYS,
    directory: Path | None = None,
    now: float | None = None,
    keep: Iterable[str] = (),
    prefix: str = "",
) -> int:
    """Delete checkpoints (and orphaned temp files) older than `max_age_days`
    whose run id starts with `prefix`, except those of the run ids in `keep`:
    a run that can still be resumed needs its checkpoint, or resuming would
    pay for its finished steps again.

    Returns how many files were removed. Never raises: a cleanup failure must
    not stop the app from starting.
    """
    target_dir = directory or RUN_STATE_DIR
    if not target_dir.exists():
        return 0
    cutoff = (now if now is not None else time.time()) - max_age_days * 86_400
    kept = set(keep)
    removed = 0
    for path in [*target_dir.glob(f"{prefix}*.json"), *target_dir.glob(f"{prefix}*.json.tmp")]:
        if path.name.removesuffix(".tmp").removesuffix(".json") in kept:
            continue
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
                removed += 1
        except OSError:
            continue
    return removed
