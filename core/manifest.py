"""Run manifest: what a run was made of, so a checkpoint is only resumed by
the same run.

HARNESS_ENGINEERING_PLAN.md finding F1: `run_consulting_workflow` used to
resume any checkpoint whose `run_id` matched, whatever the caller passed in.
After a failure, editing the brief or switching the model and pressing Run
again produced one report built from two problems and two models, labelled as
the new problem. The manifest records the inputs that decide what a step
produces; `resume_mismatches` says which of them changed.

Compared on resume (a change in any of these means the completed steps no
longer belong to this run):
    input_hash     business input + uploaded data profile + saved analyses
    model          one model per run (see app.py's model picker docstring)
    prompts_hash   every prompt template the agents load
    knowledge_hash every knowledge-base file (standards and playbooks)
    schemas_hash   the output contracts in core/schemas.py

Recorded but not compared, because they do not change what a step produced:
    max_tokens, enable_fallbacks, git_sha
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel

from core.config import AppConfig
from core.schemas import AnalysisResult, BusinessProblemInput, DataProfile

SCHEMAS_PATH = Path(__file__).with_name("schemas.py")

_COMPARED_FIELDS = ("input_hash", "model", "prompts_hash", "schemas_hash", "knowledge_hash")


class RunManifest(BaseModel):
    input_hash: str
    model: str
    prompts_hash: str
    schemas_hash: str
    # Older checkpoints have no knowledge base; "" compares unequal to any hash.
    knowledge_hash: str = ""
    max_tokens: int
    enable_fallbacks: bool
    git_sha: str = "unknown"


def build_manifest(
    config: AppConfig,
    business_input: BusinessProblemInput,
    data_profile: DataProfile | None = None,
    analysis_results: list[AnalysisResult] | None = None,
) -> RunManifest:
    return RunManifest(
        input_hash=input_hash(business_input, data_profile, analysis_results or []),
        model=config.model,
        prompts_hash=directory_hash(config.prompts_dir, "*.md"),
        schemas_hash=file_hash(SCHEMAS_PATH),
        knowledge_hash=directory_hash(config.knowledge_dir, "**/*.md"),
        max_tokens=config.max_tokens,
        enable_fallbacks=config.uses_fallbacks,
        git_sha=_git_sha(),
    )


def resume_mismatches(saved: RunManifest | None, current: RunManifest) -> list[str]:
    """Names of the compared fields that differ. Empty means safe to resume.

    A checkpoint written before manifests existed has nothing to compare
    against, so it is treated as a mismatch: resuming it is exactly the
    unchecked behavior this module exists to stop.
    """
    if saved is None:
        return ["manifest_missing"]
    return [name for name in _COMPARED_FIELDS if getattr(saved, name) != getattr(current, name)]


def input_hash(
    business_input: BusinessProblemInput,
    data_profile: DataProfile | None,
    analysis_results: list[AnalysisResult],
) -> str:
    payload = {
        "business_input": business_input.model_dump(mode="json"),
        "data_profile": data_profile.model_dump(mode="json") if data_profile else None,
        "analysis_results": [item.model_dump(mode="json") for item in analysis_results],
    }
    return _sha(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8"))


def directory_hash(directory: Path, pattern: str) -> str:
    digest = hashlib.sha256()
    for path in sorted(directory.glob(pattern)):
        digest.update(path.relative_to(directory).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(_normalised_bytes(path))
        digest.update(b"\0")
    return digest.hexdigest()[:16]


def file_hash(path: Path) -> str:
    return _sha(_normalised_bytes(path)) if path.exists() else "missing"


def _normalised_bytes(path: Path) -> bytes:
    # Line endings normalised so a Windows checkout and a Linux deploy of the
    # same commit hash the same.
    return path.read_bytes().replace(b"\r\n", b"\n")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


@lru_cache(maxsize=1)
def _git_sha() -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return result.stdout.strip() or "unknown"
