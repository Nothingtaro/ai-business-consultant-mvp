"""Demo mode: replay a real run instead of paying for a new one.

The deployed app is a public URL. Wiring a live API key behind it means anyone
who finds the link can spend money, and a quota or an outage takes the demo down
on the day someone actually looks at it. Password-gating solves the cost problem
by making the link useless.

So the app boots into demo mode when no key is configured and replays runs that
were recorded once, for real, through the same pipeline. A visitor sees every
step execute through the same interface, with the real token, cache, latency and
cost numbers from the recorded run. Anyone who wants a live run pastes their own
key in the sidebar.

Recording is not automatic, and deliberately so: a demo run is a claim about what
the pipeline produces, and it should be a run someone looked at. Use
`scripts/record_demo_runs.py`.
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


def has_demo_runs(directory: Path = DEMO_RUNS_DIR) -> bool:
    return bool(load_demo_runs(directory))
