"""M3: every surface that lists workflow steps must derive from WORKFLOW_STEPS.

The audit found the sidebar step list, `startup_validation.REQUIRED_PROMPTS`,
and the demo recorder's progress line each hand-maintained a separate count
that had already drifted from the real 12-step workflow (capacity_model and
experiment_design were both missing from REQUIRED_PROMPTS, so the health check
could show green while a required prompt file for a step the run actually
depends on was missing). These tests are the regression guard for that fix.
"""

from __future__ import annotations

from pathlib import Path

from core.workflow import STEP_PROMPT_FILES, WORKFLOW_STEPS
from utils.startup_validation import REQUIRED_PROMPTS, validate_startup


def test_step_prompt_files_covers_every_workflow_step():
    assert set(STEP_PROMPT_FILES.keys()) == {step.key for step in WORKFLOW_STEPS}


def test_required_prompts_includes_system_and_every_step_prompt():
    assert "system.md" in REQUIRED_PROMPTS
    from core.orchestrator import V2_PROMPT_FILES

    expected = {"system", *STEP_PROMPT_FILES.values(), *V2_PROMPT_FILES}
    for prompt_name in expected:
        assert f"{prompt_name}.md" in REQUIRED_PROMPTS
    assert len(REQUIRED_PROMPTS) == len(expected)


def test_every_required_prompt_file_actually_exists_on_disk():
    """Catches the exact failure mode the drift caused: a step whose prompt
    file is missing but that startup validation never checked for."""
    prompts_dir = Path("prompts")
    missing = [name for name in REQUIRED_PROMPTS if not (prompts_dir / name).exists()]
    assert missing == []


def test_validate_startup_passes_with_the_real_prompt_directory(tmp_path):
    result = validate_startup(
        prompts_dir=Path("prompts"),
        sample_cases_path=Path("examples/sample_cases.json"),
        writable_dirs=(tmp_path / "logs", tmp_path / "eval_outputs"),
    )
    assert result.checks["required_prompts_present"] is True
    assert result.is_ready
