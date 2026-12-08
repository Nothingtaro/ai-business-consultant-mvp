"""Every prompt file a step loads must exist, and the list must come from the code.

The v1 chain names its prompt files in `STEP_PROMPT_FILES` and the v2 graph in
`V2_PROMPT_FILES` (built from `STEP_REGISTRY`). A hand-kept list drifted once:
two steps were added and their prompt files went unchecked. These tests read
the same mappings the agents use, so a step added without its prompt file
fails here instead of at its first live call.
"""

from __future__ import annotations

from pathlib import Path

from core.orchestrator import V2_PROMPT_FILES
from core.workflow import STEP_PROMPT_FILES, WORKFLOW_STEPS

PROMPTS_DIR = Path("prompts")


def test_step_prompt_files_covers_every_workflow_step():
    assert set(STEP_PROMPT_FILES.keys()) == {step.key for step in WORKFLOW_STEPS}


def test_every_prompt_file_a_step_loads_exists_on_disk():
    required = dict.fromkeys(("system", *STEP_PROMPT_FILES.values(), *V2_PROMPT_FILES))
    missing = [f"{name}.md" for name in required if not (PROMPTS_DIR / f"{name}.md").exists()]
    assert missing == []
