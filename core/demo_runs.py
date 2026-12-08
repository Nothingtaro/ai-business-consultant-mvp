"""Recorded runs: replay a real run instead of paying for a new one.

A public deployment with a live API key behind it lets anyone who finds the
link spend money, and a quota or an outage takes it down on the day someone
looks. So the workspace offers recorded examples: runs made once, for real,
through the same pipeline, with their own token, latency and cost figures.
The API lists and exports them like any run (`/api/demo-runs`); when the server
has no key, the workspace shows them in the sidebar, and a visitor who wants a
live run adds their own key in Settings.

Recording is not automatic, and deliberately so: a recorded run is a claim about
what the pipeline produces, and it should be a run someone looked at. The
examples in `examples/runs/` are v2 runs copied unchanged from
`examples/eval_baselines/` (see the README there). `save_demo_run` also writes
the v1 chain's runs for `scripts/record_demo_runs.py`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import ValidationError

from core.schemas import FinalConsultingReport


DEMO_RUNS_DIR = Path("examples/runs")
RUN_SUFFIX = ".run.json"


class DemoRun:
    """One recorded run: its case name and the report it produced."""

    def __init__(self, name: str, report: FinalConsultingReport, path: Path) -> None:
        self.name = name
        self.report = report
        self.path = path

    @property
    def step_count(self) -> int:
        return len(self.report.usage.steps)


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug or "case"


def run_path(name: str, directory: Path = DEMO_RUNS_DIR) -> Path:
    return directory / f"{slugify(name)}{RUN_SUFFIX}"


def save_demo_run(name: str, report: FinalConsultingReport, directory: Path = DEMO_RUNS_DIR) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = run_path(name, directory)
    payload = {"name": name, "report": report.model_dump(mode="json")}
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    return path


def load_demo_run(path: Path) -> DemoRun | None:
    """Return the run, or None if the file is unreadable or out of date.

    A stored run is a serialized schema, so a schema change can strand one. That
    is a missing demo, not a crash: the app falls back to the runs that still
    load and says how many it found.
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        report = FinalConsultingReport.model_validate(payload["report"])
    except (OSError, json.JSONDecodeError, KeyError, ValidationError):
        return None
    name = payload.get("name") or path.stem.replace(RUN_SUFFIX, "")
    return DemoRun(name=name, report=report, path=path)


def load_demo_runs(directory: Path = DEMO_RUNS_DIR) -> list[DemoRun]:
    if not directory.exists():
        return []
    runs = [load_demo_run(path) for path in sorted(directory.glob(f"*{RUN_SUFFIX}"))]
    return [run for run in runs if run is not None]

