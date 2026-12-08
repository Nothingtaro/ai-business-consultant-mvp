"""HTTP API for the React workspace.

A thin layer over `core/orchestrator.py`: it owns no business logic. Runs
execute in a background thread and publish events (plan chosen, step done,
finished, failed, cancelled) that the client reads over Server-Sent Events.

Runs belong to a visitor: an anonymous id in an HttpOnly cookie, stored only
as a hash. A visitor sees, exports, stops and deletes only their own runs.
Live runs are held in memory and written to SQLite
(`api/store.py`) at every status change, so history survives a restart; a
run that was in flight when the server stopped becomes `interrupted` and can
be resumed from its checkpoint.

Stopping a run is cooperative: the orchestrator checks the run's
stop flag before every layer and step, so the call in flight finishes, is
checkpointed, and the run can resume later. Spend on the server's key is
capped per visitor and per day (`MAX_VISITOR_DAILY_COST_USD`,
`MAX_DAILY_COST_USD`).

A visitor-supplied API key is passed to the run's config and never stored on
the run record, written to the database, returned, or logged.

Run locally:  .venv/Scripts/python.exe -m uvicorn api.main:app --reload --port 8000
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from api import guards, store as store_module
from api.headers import PAGE_CSP, SecurityHeaders
from api.guards import number_from_env as _number_from_env
from core.config import MODEL_OPTIONS, AppConfig, budget_from_env
from core.demo_runs import load_demo_runs, slugify
from core.orchestrator import FULL_STEPS, USER_MODES, RunCancelledError, RunNeedsInputError, run_orchestrated
from core.run_state import delete_run_state, purge_stale_run_states
from core.schemas import (
    BusinessProblemInput,
    DataProfile,
    EconomicsInput,
    ExecutionPlan,
    FinalConsultingReport,
    RoutingDecision,
)
from core.workflow import ResumeMismatchError
from tools.data_profiler import profile_uploaded_dataset
from utils.app_logging import get_app_logger
from utils.llm_client import (
    AgentCallError,
    AgentContextBudgetError,
    AgentProviderError,
    AgentRefusalError,
    AgentSchemaError,
    AgentTruncationError,
    RunBudgetExceededError,
)
from utils.markdown_exporter import build_markdown_report

SAMPLE_CASES_PATH = Path("examples/sample_cases.json")
BASELINE_RUNS_DIR = Path("examples/eval_baselines/v1-fixed-chain-haiku-5-5/runs")
WEB_DIST = Path("web/dist")
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
# Room for the multipart framing around the file itself.
UPLOAD_OVERHEAD_BYTES = 64 * 1024
# Every other body is a small JSON request; the largest the UI sends is a few KB.
MAX_JSON_BODY_BYTES = 1024 * 1024


def _body_limit(path: str) -> tuple[int, str]:
    """The most a request to `path` may send, read per request (api/guards.py)."""
    if path == "/api/datasets":
        return (MAX_UPLOAD_BYTES + UPLOAD_OVERHEAD_BYTES,
                f"The file is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB. Upload a smaller extract.")
    return MAX_JSON_BODY_BYTES, "The request is too large."


app = FastAPI(title="AI Consulting OS API", version="2.0")
app.add_middleware(guards.BodySizeLimit, limit_for=_body_limit)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["*"],
    allow_headers=["*"],
)
# Last added runs first, so every response gets these, a 413 or a CORS
# preflight included (api/headers.py).
app.add_middleware(SecurityHeaders)


# --- In-memory state ----------------------------------------------------------


@dataclass
class Dataset:
    id: str
    frame: pd.DataFrame
    profile: DataProfile
    visitor: str = ""
    created: float = field(default_factory=time.monotonic)
    # Bytes the frame holds in memory, counted against MAX_DATASETS_MB.
    size: int = 0


ACTIVE = ("queued", "running")
# Statuses a run can be resumed from: its checkpoint holds the finished steps.
RESUMABLE = ("cancelled", "interrupted", "failed")
# `awaiting_input`: paused after routing, before any agent ran (the
# pre-flight). Not active, so it holds no run slot; the event stream ends.
TERMINAL = ("done", "failed", "cancelled", "interrupted", "awaiting_input")

# Mid-run direction from the user: at most this many messages per run, each
# capped, so a run's instructions cannot grow without bound.
MAX_STEERING_MESSAGES = 5
MAX_STEERING_CHARS = 1000


@dataclass
class RunRecord:
    id: str
    request: dict[str, Any]
    mode: str
    model: str
    created_at: str
    visitor: str = ""
    status: str = "queued"  # queued | running | done | failed | cancelled | interrupted | awaiting_input
    plan: ExecutionPlan | None = None
    completed: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)
    report: FinalConsultingReport | None = None
    error: dict[str, Any] | None = None
    started: float = field(default_factory=time.perf_counter)
    wall_seconds: float | None = None
    # What the run has spent so far, including steps paid for before a stop
    # and the routing call before a pre-flight pause. Updated after every
    # step while the run works, and never lowered: this, not the report's
    # usage, is the spend that counts toward the daily caps.
    cost_usd: float = 0.0
    # While the run works on the server's key: the most it can have spent by
    # the time it ends, held against the daily caps (see `_admit`). 0 when
    # not working or on the visitor's own key. Not stored.
    reserved_usd: float = field(default=0.0, repr=False)
    # Spend from earlier attempts that this attempt's orchestrator usage does
    # not include: the routing call paid before a pre-flight pause. A resume
    # needs none, because its checkpoint's usage carries what came before.
    carried_usd: float = field(default=0.0, repr=False)
    uses_server_key: bool = False
    # The orchestrator's checkpoint id; resuming passes it back.
    core_run_id: str = ""
    # The full request minus the API key, kept server-side so a finished run
    # can be run again on another model or resumed. Never returned by the API.
    rerun_body: dict[str, Any] = field(default_factory=dict, repr=False)
    cancel: threading.Event = field(default_factory=threading.Event, repr=False)
    deleted: bool = False
    # The chat thread this run is a turn of; a thread's first run has its own id.
    thread_id: str = ""
    # While `awaiting_input`: the router's questions, the plan, its decision
    # (reused on continue, so routing is not paid twice) and a cost estimate.
    pending: dict[str, Any] | None = None
    # Direction the user added while the run went: [{"message", "at"}].
    steering: list[dict[str, Any]] = field(default_factory=list)

    @property
    def message(self) -> str:
        """What the visitor typed for this turn (a follow-up's `problem`
        also carries the conversation so far, for the agents)."""
        return self.request.get("message") or self.request.get("problem", "")

    @property
    def resumable(self) -> bool:
        if self.status not in RESUMABLE or not self.rerun_body:
            return False
        return self.status != "failed" or bool((self.error or {}).get("retryable"))

    def summary(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "thread_id": self.thread_id or self.id,
            "title": self.message[:120],
            "mode": self.plan.mode if self.plan else self.mode,
            "status": self.status,
            "stop_requested": self.cancel.is_set() and self.status in ACTIVE,
            "resumable": self.resumable,
            "created_at": self.created_at,
            "steps": len(self.plan.steps) if self.plan else None,
            "steps_done": len(self.completed),
            "cost_usd": round(self.cost_usd, 4),
        }

    def to_row(self, status: str | None = None) -> dict[str, Any]:
        return {
            "id": self.id, "visitor": self.visitor, "created_at": self.created_at, "status": status or self.status,
            "uses_server_key": self.uses_server_key,
            "cost_usd": self.cost_usd,
            "payload": {
                "request": self.request, "mode": self.mode, "model": self.model,
                "plan": self.plan.model_dump(mode="json") if self.plan else None,
                "completed": self.completed, "events": self.events,
                "report": self.report.model_dump(mode="json") if self.report else None,
                "error": self.error, "wall_seconds": self.wall_seconds,
                "core_run_id": self.core_run_id, "rerun_body": self.rerun_body,
                "thread_id": self.thread_id, "pending": self.pending, "steering": self.steering,
            },
        }

    @classmethod
    def from_row(cls, row: dict[str, Any]) -> "RunRecord":
        data = row["payload"]
        record = cls(
            id=row["id"], request=data.get("request", {}), mode=data.get("mode", "auto"),
            model=data.get("model", ""), created_at=row["created_at"], visitor=row["visitor"],
            status=row["status"], completed=list(data.get("completed", [])), events=list(data.get("events", [])),
            error=data.get("error"), wall_seconds=data.get("wall_seconds"), cost_usd=float(row["cost_usd"] or 0),
            uses_server_key=row["uses_server_key"], core_run_id=data.get("core_run_id", ""),
            rerun_body=data.get("rerun_body", {}), thread_id=data.get("thread_id") or row["id"],
            pending=data.get("pending"), steering=list(data.get("steering") or []),
        )
        if data.get("plan"):
            record.plan = ExecutionPlan.model_validate(data["plan"])
        if data.get("report"):
            record.report = FinalConsultingReport.model_validate(data["report"])
        return record


_lock = threading.Lock()
_runs: dict[str, RunRecord] = {}
_datasets: dict[str, Dataset] = {}
_datasets_lock = threading.Lock()
_store: store_module.RunStore | None = None


def _db() -> store_module.RunStore:
    """The store, opened on first use. Runs that were in flight when the
    server last stopped are loaded as `interrupted`."""
    global _store
    with _lock:
        if _store is not None:
            return _store
        _store = store_module.RunStore()
        for row in _store.load_all():
            try:
                record = RunRecord.from_row(row)
            except Exception:  # a row from an older schema is skipped, never fatal
                get_app_logger().warning("workspace_db_row_skipped run=%s", row.get("id"))
                continue
            if record.status in ACTIVE:
                record.status = "interrupted"
                record.error = {
                    "kind": "interrupted",
                    "message": "The server restarted before this run finished. Finished steps are saved; Resume continues from there.",
                    "retryable": True,
                }
                _store.save(record.to_row())
            _runs.setdefault(record.id, record)
        return _store


_last_created = ""


def _creation_time() -> str:
    """Now, to the microsecond, and always later than the previous run's.

    A thread's turns are ordered by it, and the system clock may tick only
    once a millisecond (it does on Windows): two turns sent in the same tick
    shared a timestamp and fell back to their random ids for order."""
    global _last_created
    with _lock:
        now = datetime.now(timezone.utc)
        if _last_created and now <= (last := datetime.fromisoformat(_last_created)):
            now = last + timedelta(microseconds=1)
        _last_created = now.isoformat(timespec="microseconds")
        return _last_created


def _persist(record: RunRecord, status: str | None = None) -> None:
    if not record.deleted:
        _db().save(record.to_row(status))


def _emit(record: RunRecord, event: dict[str, Any], status: str | None = None) -> None:
    with _lock:
        if status is not None:
            # In one step with the event: a stream that sees the run end has
            # its last event too, and a client that reads the status acts on it.
            record.status = status
        # `ts` is wall-clock, so the UI can show a live "12s" on a running step.
        record.events.append({**event, "seq": len(record.events), "at": time.perf_counter() - record.started,
                              "ts": time.time()})


# --- Visitors -------------------------------------------------------------------

VISITOR_COOKIE = "aco_visitor"
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{24,64}$")


def current_visitor(request: Request, response: Response) -> str:
    """An anonymous visitor id from an HttpOnly cookie, issued on first
    contact. Only its SHA-256 hash is used as the owner of runs, so the
    database never holds a value that could be replayed as the cookie."""
    token = request.cookies.get(VISITOR_COOKIE, "")
    if not _TOKEN.fullmatch(token):
        token = secrets.token_urlsafe(24)
        response.set_cookie(
            VISITOR_COOKIE, token, max_age=365 * 24 * 3600, httponly=True, samesite="lax",
            secure=request.url.scheme == "https", path="/",
        )
    return hashlib.sha256(token.encode()).hexdigest()


# --- Spend guard ------------------------------------------------------------------

DEFAULT_MAX_DAILY_COST_USD = 5.0
DEFAULT_MAX_VISITOR_DAILY_COST_USD = 1.0
MAX_ACTIVE_RUNS_PER_VISITOR = 2

# A run that has not finished in this long stops at its next safe point, like a
# Stop request: finished steps are kept and Resume continues. The cost cap
# bounds spend; this bounds a run stuck on slow or retried calls.
# MAX_RUN_SECONDS=0 turns it off.
DEFAULT_MAX_RUN_SECONDS = 1800.0

def client_ip(request: Request) -> str:
    """The caller's address, as the server reports it. The app never reads
    `X-Forwarded-For` itself: any client can send one. Behind a reverse
    proxy, uvicorn replaces the address from that header only when the
    proxy's own address is in FORWARDED_ALLOW_IPS, and reads the chain from
    the right, so an address a client puts in front is never the one used
    (docs/deployment.md)."""
    return request.client.host if request.client else "unknown"


def _day_start_iso() -> str:
    now = datetime.now(timezone.utc)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")


# Runs whose thread is working or about to start, including one deleted while
# it works. Each holds `reserved_usd` against the daily caps until its final
# spend is in the database. Read and changed only under `_spend_lock`, which
# also covers the checks that read it, so runs admitted at the same moment
# cannot each be given the same allowance.
_executing: dict[str, RunRecord] = {}
_spend_lock = threading.Lock()


def _guard_spend(visitor: str, uses_server_key: bool, config: AppConfig, already_spent: float = 0.0) -> AppConfig:
    """Refuse a run that would exceed today's caps on the server's key, and
    set the run's own cap to what is left. Call with `_spend_lock` held.

    A run in progress counts at its reservation, not at what the database
    holds for it: its spend is only known when it ends, and counting the
    database alone let every run started together take the whole allowance.
    (A run resumed today that began on an earlier day counts in full: an
    overcount, never an undercount.)

    `already_spent` is what a resumed run spent before it stopped. The
    orchestrator's cap covers the whole run, so that is added to what is left
    of the day, never on top of MAX_RUN_COST_USD.
    A visitor's own key is their money: only the run cap applies."""
    active = sum(1 for r in _executing.values() if r.visitor == visitor)
    if active >= MAX_ACTIVE_RUNS_PER_VISITOR:
        raise HTTPException(429, f"You already have {active} runs in progress. Wait for one to finish or stop it.")
    if not uses_server_key:
        return config
    since = _day_start_iso()
    holding = [r for r in _executing.values() if r.reserved_usd > 0]
    remaining = []
    for cap, owner, message in (
        (budget_from_env("MAX_VISITOR_DAILY_COST_USD", DEFAULT_MAX_VISITOR_DAILY_COST_USD), visitor,
         "You have used today's allowance on the demo key. Add your own API key in Settings, or come back tomorrow (UTC)."),
        (budget_from_env("MAX_DAILY_COST_USD", DEFAULT_MAX_DAILY_COST_USD), None,
         "The demo key has reached today's spending limit. Add your own API key in Settings, or come back tomorrow (UTC)."),
    ):
        if cap is None:
            continue
        written = _db().server_key_spend_since(since, owner, exclude_ids=[r.id for r in holding])
        held = sum(max(r.reserved_usd, r.cost_usd) for r in holding if owner is None or r.visitor == owner)
        left = cap - written - held
        if left <= 0.005:
            raise HTTPException(429, message)
        remaining.append(left)
    if remaining:
        allowed = round(min(remaining) + already_spent, 4)
        if config.max_run_cost_usd is None or allowed < config.max_run_cost_usd:
            config = replace(config, max_run_cost_usd=allowed)
    return config


def _admit(
    record: RunRecord, config: AppConfig, *, uses_server_key: bool, ip: str | None = None, already_spent: float = 0.0
) -> AppConfig:
    """Check the caps and reserve the run's share as one step. `ip` is given
    for a new or resumed run (it counts toward the hourly per-IP limits,
    api/guards.py), not for a run that continues after its pre-flight.
    Every admitted run must reach `_release`.

    The reservation is what the run has spent plus the most it may still
    spend: its cap minus `already_spent`, the part of its spend the
    orchestrator's usage already includes (a resume) - a run continuing after
    its pre-flight carries the routing call, which that usage does not."""
    with _spend_lock:
        if record.id in _executing:
            raise HTTPException(409, "This run is already working.")
        config = _guard_spend(record.visitor, uses_server_key, config, already_spent)
        if ip is not None:
            guards.take(ip, guards.RUNS, *((guards.SERVER_KEY_RUNS,) if uses_server_key else ()))
        record.carried_usd = max(record.cost_usd - already_spent, 0.0)
        record.reserved_usd = 0.0
        if uses_server_key:
            headroom = config.max_run_cost_usd - already_spent if config.max_run_cost_usd is not None else 0.0
            record.reserved_usd = record.cost_usd + max(headroom, 0.0)
        _executing[record.id] = record
    return config


def _release(record: RunRecord) -> None:
    with _spend_lock:
        _executing.pop(record.id, None)
        record.reserved_usd = 0.0


# --- Request models -------------------------------------------------------------


# Lengths for request fields. Every value is stored with its run, so none is
# unbounded; each is far above what the UI or the sample cases send.
BRIEF_FIELD_CHARS = 2000
ID_CHARS = 64
API_KEY_CHARS = 256


class RunRequest(BaseModel):
    problem: str = Field(min_length=3, max_length=8000)
    budget: str = Field(default="Not specified", max_length=BRIEF_FIELD_CHARS)
    geography: str = Field(default="Not specified", max_length=BRIEF_FIELD_CHARS)
    target_customers: str = Field(default="Not specified", max_length=BRIEF_FIELD_CHARS)
    constraints: str = Field(default="Not specified", max_length=BRIEF_FIELD_CHARS)
    expected_output: str = Field(default="Not specified", max_length=BRIEF_FIELD_CHARS)
    economics: EconomicsInput | None = None
    mode: str = Field(default="auto", max_length=ID_CHARS)
    model: str | None = Field(default=None, max_length=ID_CHARS)
    dataset_id: str | None = Field(default=None, max_length=ID_CHARS)
    follow_up_of: str | None = Field(default=None, max_length=ID_CHARS,
                                     description="Reuse a finished run's results, e.g. for a deck.")
    web_research: bool = Field(default=False, description="Search the public web for facts before the agents run (extra cost).")
    thread_id: str | None = Field(default=None, max_length=ID_CHARS,
                                  description="Post this message as a follow-up in an existing chat thread.")
    skip_preflight: bool = Field(default=False, description="Start at once: no clarifying questions, no plan approval.")
    api_key: str | None = Field(default=None, max_length=API_KEY_CHARS,
                                description="Visitor's own key; never stored or returned.")


# --- Metadata ---------------------------------------------------------------------


DEFAULT_MODEL_ID = "claude-haiku-5-5"

# The three current models the workspace offers first; older ones stay
# selectable under "Older models". (family, one-line guidance)
MODEL_TIERS: dict[str, tuple[str, str]] = {
    "claude-haiku-5-5": ("Haiku", "Fastest and cheapest. The default: the harness carries the method."),
    "claude-sonnet-5-5": ("Sonnet", "Stronger reasoning for contested or ambiguous decisions."),
    "claude-opus-5-5": ("Opus", "Most capable, for high-stakes briefs where depth outweighs cost."),
}

# Average tokens of a full v2 engagement, measured on the six sample cases
# (examples/eval_baselines/v2-routed-haiku-5-5). Larger models write longer
# answers, so the estimate for them is a floor, and the UI says "about".
TYPICAL_FULL_RUN_TOKENS = (355_000, 78_000)


def _estimate_full_run_usd(option) -> float:
    tokens_in, tokens_out = TYPICAL_FULL_RUN_TOKENS
    return round((tokens_in * option.input_per_mtok + tokens_out * option.output_per_mtok) / 1_000_000, 2)


@app.get("/api/meta")
def meta() -> dict[str, Any]:
    config = AppConfig.from_env()
    return {
        "models": [
            {"id": o.model_id, "label": o.label, "input_per_mtok": o.input_per_mtok,
             "output_per_mtok": o.output_per_mtok, "context_window": o.context_window,
             "family": MODEL_TIERS.get(o.model_id, ("", ""))[0],
             "summary": MODEL_TIERS.get(o.model_id, ("", ""))[1],
             "current": o.model_id in MODEL_TIERS,
             "est_full_run_usd": _estimate_full_run_usd(o)}
            for o in MODEL_OPTIONS
        ],
        "default_model": DEFAULT_MODEL_ID,
        "server_has_key": config.has_api_key,
        "modes": list(USER_MODES),
        "max_run_cost_usd": config.max_run_cost_usd,
        "demo_available": bool(_demo_runs()),
    }


@app.get("/api/sample-cases")
def sample_cases() -> list[dict[str, Any]]:
    if not SAMPLE_CASES_PATH.exists():
        return []
    cases = json.loads(SAMPLE_CASES_PATH.read_text(encoding="utf-8"))
    return [
        {
            "name": case["name"],
            "problem": case.get("business_problem") or case.get("problem", ""),
            "budget": case.get("budget", ""),
            "geography": case.get("geography", ""),
            "target_customers": case.get("target_customers", ""),
            "constraints": case.get("constraints", ""),
            "expected_output": case.get("expected_output", ""),
            "economics": case.get("economics"),
        }
        for case in cases
        if isinstance(case, dict) and case.get("name")
    ]


def _demo_runs():
    runs = load_demo_runs()
    if not runs and BASELINE_RUNS_DIR.exists():
        runs = load_demo_runs(BASELINE_RUNS_DIR)
    return runs


@app.get("/api/demo-runs")
def demo_runs() -> list[dict[str, Any]]:
    return [
        {"slug": slugify(run.name), "name": run.name, "steps": run.step_count,
         "cost_usd": round(run.report.usage.cost_usd, 4),
         "mode": run.report.execution_plan.mode if run.report.execution_plan else "full"}
        for run in _demo_runs()
    ]


@app.get("/api/demo-runs/{slug}")
def demo_run(slug: str) -> dict[str, Any]:
    for run in _demo_runs():
        if slugify(run.name) == slug:
            return {"name": run.name, "report": run.report.model_dump(mode="json")}
    raise HTTPException(404, "No demo run with that name.")


# --- Datasets -----------------------------------------------------------------------


# Uploaded tables live in memory only, so they are bounded: a visitor keeps
# their newest few, each expires after a day, and all of them together stay
# under MAX_DATASETS_MB (the oldest leave first). A run that already started
# holds its own reference to its table; a later resume or follow-up asks for
# the file again, as it does after a restart.
MAX_DATASETS_PER_VISITOR = 3
DATASET_TTL_SECONDS = 24 * 3600.0
DEFAULT_MAX_DATASETS_MB = 512.0


def _upload_allowance(request: Request) -> None:
    guards.take(client_ip(request), guards.UPLOADS)


def _expire_datasets(now: float) -> None:
    """Drop expired tables. Call with `_datasets_lock` held."""
    for dataset in [d for d in _datasets.values() if now - d.created > DATASET_TTL_SECONDS]:
        del _datasets[dataset.id]


def _keep_dataset(dataset: Dataset) -> None:
    """Hold a new table, making room under the per-visitor and memory caps."""
    budget = int(_number_from_env("MAX_DATASETS_MB", DEFAULT_MAX_DATASETS_MB) * 1024 * 1024)
    if budget and dataset.size > budget:
        raise HTTPException(413, "This table is too large for the server to hold. Upload a smaller extract.")
    with _datasets_lock:
        _expire_datasets(time.monotonic())
        mine = sorted((d for d in _datasets.values() if d.visitor == dataset.visitor), key=lambda d: d.created)
        for old in mine[: max(len(mine) - MAX_DATASETS_PER_VISITOR + 1, 0)]:
            del _datasets[old.id]
        if budget:
            total = dataset.size + sum(d.size for d in _datasets.values())
            for old in sorted(_datasets.values(), key=lambda d: d.created):
                if total <= budget:
                    break
                del _datasets[old.id]
                total -= old.size
        _datasets[dataset.id] = dataset


def _owned_dataset(dataset_id: str | None, visitor: str) -> Dataset | None:
    """The visitor's table, or None when it is missing, expired or another visitor's."""
    if not dataset_id:
        return None
    with _datasets_lock:
        _expire_datasets(time.monotonic())
        dataset = _datasets.get(dataset_id)
    return dataset if dataset is not None and dataset.visitor == visitor else None


def _read_table(raw: bytes, name: str) -> tuple[pd.DataFrame, DataProfile, int]:
    frame, profile = profile_uploaded_dataset(io.BytesIO(raw), name)
    return frame, profile, int(frame.memory_usage(deep=True).sum())


@app.post("/api/datasets", dependencies=[Depends(_upload_allowance)])
async def upload_dataset(file: UploadFile = File(...), visitor: str = Depends(current_visitor)) -> dict[str, Any]:
    name = file.filename or "upload"
    if not name.lower().endswith((".csv", ".xlsx", ".xls")):
        raise HTTPException(400, "Upload a CSV or Excel file (.csv, .xlsx).")
    raw = await file.read(MAX_UPLOAD_BYTES + 1)  # one byte past the cap is enough to know
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, f"The file is larger than {MAX_UPLOAD_BYTES // (1024 * 1024)} MB. Upload a smaller extract.")
    try:
        # Parsing takes seconds on a large file: off the event loop, so every
        # other request (and every open event stream) keeps moving meanwhile.
        frame, profile, size = await run_in_threadpool(_read_table, raw, name)
    except Exception as exc:  # pandas raises many types for malformed files
        raise HTTPException(400, f"The file could not be read as a table: {exc}") from exc
    dataset_id = f"ds_{secrets.token_hex(6)}"
    _keep_dataset(Dataset(dataset_id, frame, profile, visitor, size=size))
    return {"dataset_id": dataset_id, "profile": profile.model_dump(mode="json")}


# --- Runs -----------------------------------------------------------------------------


def _config_for(body_model: str | None, api_key: str | None) -> tuple[AppConfig, bool]:
    config = AppConfig.from_env().with_model(body_model or DEFAULT_MODEL_ID)
    uses_server_key = not api_key
    if api_key:
        config = config.with_api_key(api_key)
    if not config.has_api_key:
        raise HTTPException(400, "No API key is configured on the server. Add your own key in Settings, or open a demo run.")
    if config.option is None:
        raise HTTPException(400, f"Unknown model {config.model!r}.")
    return config, uses_server_key


def _inputs_for(body: RunRequest, visitor: str) -> tuple[BusinessProblemInput, Dataset | None, list | None]:
    """The run's inputs, checked for ownership: a dataset or a source run
    from another visitor is reported as missing, never shown to exist."""
    dataset = _owned_dataset(body.dataset_id, visitor)
    if body.dataset_id and dataset is None:
        raise HTTPException(404, "That dataset is no longer loaded. Upload it again.")
    prior = None
    if body.follow_up_of:
        source = _runs.get(body.follow_up_of)
        if source is None or source.deleted or source.visitor != visitor or source.report is None:
            raise HTTPException(404, "The run to follow up on is not available.")
        prior = source.report.intermediate_results
    business_input = BusinessProblemInput(
        problem=body.problem.strip(), budget=body.budget or "Not specified",
        geography=body.geography or "Not specified", target_customers=body.target_customers or "Not specified",
        constraints=body.constraints or "Not specified", expected_output=body.expected_output or "Not specified",
        economics=body.economics,
    )
    return business_input, dataset, prior


@app.post("/api/runs", status_code=202)
def start_run(
    body: RunRequest, visitor: str = Depends(current_visitor), ip: str = Depends(client_ip)
) -> dict[str, str]:
    if body.mode not in USER_MODES:
        raise HTTPException(400, f"mode must be one of {', '.join(USER_MODES)}.")
    _db()
    _maybe_apply_retention()
    config, uses_server_key = _config_for(body.model, body.api_key)
    message = body.problem.strip()
    thread_prior: list | None = None
    if body.thread_id:
        body, thread_prior = _as_follow_up(body, visitor)
    business_input, dataset, prior = _inputs_for(body, visitor)
    if thread_prior is not None:
        prior = thread_prior

    run_id = _new_run_id()
    record = RunRecord(
        id=run_id,
        request={**body.model_dump(exclude={"api_key", "economics", "thread_id"}), "message": message},
        mode=body.mode, model=config.model,
        created_at=_creation_time(),
        visitor=visitor, uses_server_key=uses_server_key, core_run_id=f"{API_RUN_PREFIX}{run_id}",
        # The composed request, so a resume rebuilds exactly the same input.
        rerun_body=body.model_dump(exclude={"api_key", "model", "thread_id"}),
        thread_id=body.thread_id or run_id,
    )
    config = _admit(record, config, uses_server_key=uses_server_key, ip=ip)
    with _lock:
        _runs[run_id] = record
    _launch(record, business_input, config, dataset, prior,
            preflight_check=body.mode == "auto" and not body.skip_preflight,
            allow_questions=not body.thread_id)
    return {"run_id": run_id}


class RerunRequest(BaseModel):
    model: str = Field(max_length=ID_CHARS)
    api_key: str | None = Field(default=None, max_length=API_KEY_CHARS,
                                description="Visitor's own key; never stored or returned.")


@app.post("/api/runs/{run_id}/rerun", status_code=202)
def rerun(
    run_id: str, body: RerunRequest, visitor: str = Depends(current_visitor), ip: str = Depends(client_ip)
) -> dict[str, str]:
    """Run the same request again on another model. One model per run: this
    is a new run from scratch (fresh routing, no shared checkpoint), so the
    two answers can be compared side by side."""
    source = _owned(run_id, visitor)
    if not source.rerun_body:
        raise HTTPException(404, "That run is no longer available to run again.")
    if source.thread_id and source.thread_id != source.id:
        # A follow-up is asked again in its own thread, with the thread's context.
        fields = {k: v for k, v in source.rerun_body.items() if k not in ("problem", "follow_up_of", "dataset_id")}
        return start_run(RunRequest(**{**fields, "problem": source.message, "thread_id": source.thread_id,
                                       "model": body.model, "api_key": body.api_key}), visitor, ip)
    # A thread's first request starts a fresh thread on the other model, so the
    # two answers can be compared without one seeing the other.
    return start_run(RunRequest(**source.rerun_body, model=body.model, api_key=body.api_key), visitor, ip)


# --- Chat threads -------------------------------------------------------------------

# How much of the conversation a follow-up carries: the last few turns, each
# answer cut to a paragraph. The structured analysis travels separately as
# prior results; this is what the visitor and the consultant said.
THREAD_TURNS_IN_CONTEXT = 4
TURN_ANSWER_CHARS = 700


def _thread_runs(thread_id: str, visitor: str) -> list[RunRecord]:
    with _lock:
        runs = [r for r in _runs.values()
                if (r.thread_id or r.id) == thread_id and r.visitor == visitor and not r.deleted]
    return sorted(runs, key=lambda r: (r.created_at, r.id))


def answer_text(report: FinalConsultingReport | None) -> str:
    """The consultant's answer for a turn, in a sentence or a paragraph."""
    if report is None:
        return ""
    if report.conversation_reply:
        return report.conversation_reply.reply
    if report.advisor_answer:
        return report.advisor_answer.answer
    if report.executive_memo and report.executive_memo.recommendation:
        return report.executive_memo.recommendation
    if report.data_insight:
        return report.data_insight.headline
    if report.root_cause and report.root_cause.most_likely_root_causes:
        return "Most likely causes: " + "; ".join(report.root_cause.most_likely_root_causes[:3])
    if report.deck_outline:
        return report.deck_outline.governing_thought
    return ""


def _as_follow_up(body: RunRequest, visitor: str) -> tuple[RunRequest, list]:
    """A message in a thread becomes a request the agents can answer in
    context: the brief's fields carry over from the thread's first request,
    the problem text carries the recent conversation, and the thread's
    finished analysis becomes prior results (minus earlier direct answers and
    chat replies, so this turn's message gets its own)."""
    runs = _thread_runs(body.thread_id or "", visitor)
    if not runs:
        raise HTTPException(404, "That conversation is not available.")
    if any(r.status in ACTIVE for r in runs):
        raise HTTPException(409, "The consultant is still working on the last message. Wait for it, or stop it first.")
    root = runs[0]
    lines = [f"Follow-up question: {body.problem.strip()}", "", "Conversation so far:"]
    for run in runs[-THREAD_TURNS_IN_CONTEXT:]:
        lines.append(f"- Client: {run.message}")
        answer = " ".join(answer_text(run.report).split())
        if answer:
            cut = answer if len(answer) <= TURN_ANSWER_CHARS else answer[:TURN_ANSWER_CHARS].rsplit(" ", 1)[0] + " [...]"
            lines.append(f"- Consultant: {cut}")
    problem = "\n".join(lines)[:8000]

    prior: dict[str, Any] = {}
    for run in runs:
        for result in (run.report.intermediate_results if run.report else []):
            if result.key not in ("advisor", "conversation"):
                prior[result.key] = result  # a later turn's result replaces an earlier one
    carried = {k: v for k, v in root.rerun_body.items()
               if k in ("budget", "geography", "target_customers", "constraints", "expected_output", "economics")}
    dataset_id = root.rerun_body.get("dataset_id")
    composed = body.model_copy(update={
        **carried, "problem": problem, "follow_up_of": None,
        "dataset_id": dataset_id if _owned_dataset(dataset_id, visitor) else None,
    })
    return composed, list(prior.values())


def _thread_summary(runs: list[RunRecord]) -> dict[str, Any]:
    root, last = runs[0], runs[-1]
    # "Hi" is a poor name for a conversation: use the first message that was
    # more than small talk, once there is one.
    named = next((r for r in runs if not (r.report and r.report.conversation_reply)), root)
    return {
        "id": root.thread_id or root.id,
        "title": named.message[:120],
        "status": last.status,
        "stop_requested": last.cancel.is_set() and last.status in ACTIVE,
        "updated_at": last.created_at,
        "turns": len(runs),
        "cost_usd": round(sum(r.cost_usd for r in runs), 4),
    }


@app.get("/api/threads")
def list_threads(visitor: str = Depends(current_visitor)) -> list[dict[str, Any]]:
    _db()
    _maybe_apply_retention()
    with _lock:
        ids = {r.thread_id or r.id for r in _runs.values() if r.visitor == visitor and not r.deleted}
    threads = [_thread_summary(runs) for runs in (_thread_runs(i, visitor) for i in ids) if runs]
    return sorted(threads, key=lambda t: t["updated_at"], reverse=True)


@app.get("/api/threads/{thread_id}")
def get_thread(thread_id: str, visitor: str = Depends(current_visitor)) -> dict[str, Any]:
    _db()
    runs = _thread_runs(thread_id, visitor)
    if not runs:
        raise HTTPException(404, "No conversation with that id.")
    return {**_thread_summary(runs), "runs": [_run_detail(r) for r in runs]}


@app.delete("/api/threads/{thread_id}", status_code=204)
def delete_thread(thread_id: str, visitor: str = Depends(current_visitor)) -> Response:
    _db()
    runs = _thread_runs(thread_id, visitor)
    if not runs:
        raise HTTPException(404, "No conversation with that id.")
    for run in runs:
        delete_run(run.id, visitor)
    return Response(status_code=204)


class KeyOnly(BaseModel):
    api_key: str | None = Field(default=None, max_length=API_KEY_CHARS,
                                description="Visitor's own key; never stored or returned.")


@app.post("/api/runs/{run_id}/cancel", status_code=202)
def cancel_run(run_id: str, visitor: str = Depends(current_visitor)) -> dict[str, Any]:
    """Ask a run to stop. It stops at the next safe point: the agent call in
    flight finishes and is saved, no new step starts."""
    record = _owned(run_id, visitor)
    if record.status not in ACTIVE:
        raise HTTPException(409, "This run has already finished.")
    if not record.cancel.is_set():
        record.cancel.set()
        _emit(record, {"type": "stopping"})
    return record.summary()


@app.post("/api/runs/{run_id}/resume", status_code=202)
def resume_run(
    run_id: str, body: KeyOnly | None = None, visitor: str = Depends(current_visitor), ip: str = Depends(client_ip)
) -> dict[str, Any]:
    """Continue a stopped, interrupted or retryable failed run from its
    checkpoint, on the same model and inputs (one model per run)."""
    record = _owned(run_id, visitor)
    if not record.resumable:
        raise HTTPException(409, "This run cannot be resumed. Run the request again instead.")
    request = RunRequest(**record.rerun_body, model=record.model, api_key=(body.api_key if body else None))
    config, uses_server_key = _config_for(request.model, request.api_key)
    business_input, dataset, prior = _inputs_for(request, visitor)
    # The checkpoint's usage includes what was spent before the stop, and the
    # run cap applies to the whole run.
    config = _admit(record, config, uses_server_key=uses_server_key, ip=ip, already_spent=record.cost_usd)
    record.uses_server_key = record.uses_server_key or uses_server_key
    record.cancel = threading.Event()
    record.status, record.error = "queued", None
    _emit(record, {"type": "resumed"})
    _launch(record, business_input, config, dataset, prior)
    return record.summary()


class Answer(BaseModel):
    question: str = Field(max_length=500)
    answer: str = Field(max_length=500)


class AnswerRequest(BaseModel):
    answers: list[Answer] = Field(default_factory=list, max_length=5)
    note: str = Field(default="", max_length=2000, description="Anything else the user typed instead of picking.")
    focused: bool = Field(default=False, description="Run a focused analysis instead of the full plan.")
    api_key: str | None = Field(default=None, max_length=API_KEY_CHARS,
                                description="Visitor's own key; never stored or returned.")


@app.post("/api/runs/{run_id}/answer", status_code=202)
def answer_run(run_id: str, body: AnswerRequest, visitor: str = Depends(current_visitor)) -> dict[str, Any]:
    """Continue a run paused at its pre-flight. The answers are added to the
    brief, and the run goes on with the decision the router already made, so
    routing is not paid for twice. Unanswered questions are left to the
    agents' stated assumptions."""
    record = _owned(run_id, visitor)
    if record.status != "awaiting_input" or not record.pending:
        raise HTTPException(409, "This run is not waiting for an answer.")
    lines = [f"- {a.question.strip()} {a.answer.strip()}" for a in body.answers if a.answer.strip()]
    if body.note.strip():
        lines.append(f"- {body.note.strip()}")
    rerun_body = dict(record.rerun_body)
    if lines:
        rerun_body["problem"] = (rerun_body["problem"] + "\n\nThe client clarified before the analysis started:\n"
                                 + "\n".join(lines))[:8000]
    rerun_body["skip_preflight"] = True  # a rerun or resume never asks again
    if body.focused:
        rerun_body["mode"] = "focused"

    request = RunRequest(**rerun_body, model=record.model, api_key=body.api_key)
    config, uses_server_key = _config_for(request.model, request.api_key)
    business_input, dataset, prior = _inputs_for(request, visitor)
    if record.thread_id and record.thread_id != record.id:
        prior = _thread_prior(record, visitor)
    # Not a new request, so no hourly IP count. The routing call already paid
    # (record.cost_usd) is outside the orchestrator's usage for this attempt:
    # it is held in the reservation, not added to the run's cap.
    config = _admit(record, config, uses_server_key=uses_server_key)
    decision = RoutingDecision.model_validate(record.pending["decision"]) if record.pending.get("decision") else None

    record.rerun_body = rerun_body
    record.mode = request.mode
    record.uses_server_key = record.uses_server_key or uses_server_key
    record.pending = None
    record.cancel = threading.Event()
    record.status, record.error = "queued", None
    _emit(record, {"type": "answered", "answers": [a.model_dump() for a in body.answers if a.answer.strip()],
                   "note": body.note.strip(), "focused": body.focused})
    _launch(record, business_input, config, dataset, prior, decision=None if body.focused else decision)
    return record.summary()


class SteerRequest(BaseModel):
    message: str = Field(min_length=2, max_length=MAX_STEERING_CHARS)


@app.post("/api/runs/{run_id}/steer", status_code=202)
def steer_run(run_id: str, body: SteerRequest, visitor: str = Depends(current_visitor)) -> dict[str, Any]:
    """Add direction to a run while it works. It reaches every agent that
    starts after it; agents already finished are not redone."""
    record = _owned(run_id, visitor)
    if record.status not in ACTIVE:
        raise HTTPException(409, "This run is not working right now. Send it as a new message instead.")
    message = " ".join(body.message.split())
    with _lock:
        if len(record.steering) >= MAX_STEERING_MESSAGES:
            raise HTTPException(429, f"A run takes at most {MAX_STEERING_MESSAGES} steering messages.")
        record.steering.append({"message": message, "at": time.time()})
    _emit(record, {"type": "steer", "message": message})
    _persist(record)
    return record.summary()


def _thread_prior(record: RunRecord, visitor: str) -> list:
    """The thread's analysis from the turns before `record`, as `_as_follow_up` builds it."""
    prior: dict[str, Any] = {}
    for run in _thread_runs(record.thread_id, visitor):
        if run.id == record.id:
            break
        for result in (run.report.intermediate_results if run.report else []):
            if result.key not in ("advisor", "conversation"):
                prior[result.key] = result
    return list(prior.values())


@app.delete("/api/runs/{run_id}", status_code=204)
def delete_run(run_id: str, visitor: str = Depends(current_visitor)) -> Response:
    """Delete a run and its checkpoint. A running run is stopped first and
    removed when its last call returns; its spend still counts toward the
    daily caps."""
    record = _owned(run_id, visitor)
    with _lock:
        record.deleted = True
        _runs.pop(run_id, None)
    if record.status in ACTIVE:
        record.cancel.set()  # _execute finishes the deletion when the thread ends
    else:
        _forget(record)
    return Response(status_code=204)


def _forget(record: RunRecord) -> None:
    _db().delete_keeping_spend(record.id, record.visitor, record.created_at, record.cost_usd, record.uses_server_key)
    if record.core_run_id:
        delete_run_state(record.core_run_id)


def _new_run_id() -> str:
    """An id no run in memory has: 48 random bits. Run ids were 24 bits, and
    the store replaces a row with the same id, so a busy server could draw a
    live id and overwrite another visitor's run."""
    while True:
        run_id = f"R-{secrets.token_hex(6).upper()}"
        with _lock:
            if run_id not in _runs:
                return run_id


# --- Retention ----------------------------------------------------------------------

# A conversation (its runs, their checkpoints) is deleted once its latest turn
# is older than this, so what visitors typed and uploaded is not kept forever.
# Spend on the server's key moves to the ledger first, like any deletion.
# RUN_RETENTION_DAYS=0 keeps everything.
DEFAULT_RUN_RETENTION_DAYS = 30.0
API_RUN_PREFIX = "api-"
RETENTION_CHECK_SECONDS = 3600.0
_retention_checked: float | None = None


def _maybe_apply_retention() -> None:
    """Apply retention at most once an hour. Called from requests every visit
    makes, so it also runs soon after the server starts."""
    global _retention_checked
    now = time.monotonic()
    with _lock:
        if _retention_checked is not None and now - _retention_checked < RETENTION_CHECK_SECONDS:
            return
        _retention_checked = now
    try:
        _apply_retention()
    except Exception:  # housekeeping: a failure is logged and tried again next hour
        get_app_logger().exception("retention_failed")


def _apply_retention(now: datetime | None = None) -> int:
    """Delete every conversation whose latest turn is past the retention
    period and none of whose runs is working, then checkpoints no kept run
    owns, then ledger rows no daily cap reads. Returns the runs deleted."""
    days = _number_from_env("RUN_RETENTION_DAYS", DEFAULT_RUN_RETENTION_DAYS)
    if days <= 0:
        return 0
    store = _db()
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).isoformat(timespec="microseconds")
    with _lock:
        threads: dict[str, list[RunRecord]] = {}
        for record in _runs.values():
            if not record.deleted:
                threads.setdefault(record.thread_id or record.id, []).append(record)
        expired = [record for runs in threads.values()
                   if max(r.created_at for r in runs) < cutoff and not any(r.status in ACTIVE for r in runs)
                   for record in runs]
        for record in expired:
            record.deleted = True
            _runs.pop(record.id, None)
        kept = {r.core_run_id for r in _runs.values() if r.core_run_id}
    for record in expired:
        _forget(record)
    # Only the API's own checkpoints: the eval scripts keep theirs in the same folder.
    purge_stale_run_states(max_age_days=days, keep=kept, prefix=API_RUN_PREFIX,
                           now=now.timestamp() if now is not None else None)
    # The daily caps read today's rows only; never prune today's.
    store.prune_ledger(before=min(cutoff, _day_start_iso()))
    if expired:
        get_app_logger().info("retention_deleted runs=%s days=%s", len(expired), days)
    return len(expired)


def _launch(record: RunRecord, *args: Any, **kwargs: Any) -> None:
    """Start an admitted run's thread. A run that never starts gives its
    reservation back, or it would hold a run slot and part of the day's
    allowance until the server restarts."""
    try:
        _persist(record)
        threading.Thread(target=_execute, args=(record, *args), kwargs=kwargs, daemon=True,
                         name=f"run-{record.id}").start()
    except BaseException:
        _release(record)
        raise


def _execute(record: RunRecord, *args: Any, **kwargs: Any) -> None:
    """The run's thread. `_work` gives the reservation back once the final
    spend is written; this is the safety net for a thread that fails before
    it gets there, so a hold can never outlive its run."""
    try:
        _work(record, *args, **kwargs)
    finally:
        _release(record)


def _work(
    record: RunRecord, business_input, config: AppConfig, dataset: Dataset | None, prior, *,
    decision: RoutingDecision | None = None, preflight_check: bool = False, allow_questions: bool = False,
) -> None:
    logger = get_app_logger()
    record.status = "running"
    record.started = time.perf_counter() - (record.wall_seconds or 0)
    _emit(record, {"type": "started", "model": config.model, "mode": record.mode})
    _persist(record)

    def on_plan(plan: ExecutionPlan) -> None:
        record.plan = plan
        _emit(record, {"type": "plan", "plan": plan.model_dump(mode="json")})
        _persist(record)

    def on_step(key, title, _result, done, total) -> None:
        if key not in record.completed:
            record.completed.append(key)
        _emit(record, {"type": "step", "key": key, "title": title, "done": done, "total": total})
        _persist(record)

    def on_event(event: dict[str, Any]) -> None:
        finished = event.get("type") == "step_finished"
        if finished:
            # Spend so far, in the database while the run works: if the server
            # dies mid-run, what was paid for still counts toward the caps.
            with _lock:
                record.cost_usd += float(event.get("cost_usd") or 0)
        _emit(record, event)
        if finished:
            _persist(record)

    def steering() -> list[str]:
        with _lock:
            return [item["message"] for item in record.steering]

    # Each start or resume gets the full time allowance.
    limit = _number_from_env("MAX_RUN_SECONDS", DEFAULT_MAX_RUN_SECONDS)
    deadline = time.monotonic() + limit if limit > 0 else None
    timed_out = threading.Event()

    def should_stop() -> bool:
        if record.cancel.is_set():
            return True
        if deadline is not None and time.monotonic() > deadline:
            timed_out.set()
            return True
        return False

    def spent(attempt_usd: float) -> float:
        """The run's spend once this attempt ends: what earlier attempts
        paid outside this attempt's usage, plus that usage. Never lower
        than the spend already counted from finished steps."""
        return max(record.cost_usd, record.carried_usd + attempt_usd)

    try:
        report = run_orchestrated(
            business_input, config,
            data_profile=dataset.profile if dataset else None,
            dataframe=dataset.frame if dataset else None,
            prior_results=prior,
            mode=record.mode,
            run_id=record.core_run_id or None,
            web_research=bool(record.request.get("web_research")),
            progress_callback=on_step,
            plan_callback=on_plan,
            should_stop=should_stop,
            decision=decision,
            preflight_check=preflight_check,
            allow_questions=allow_questions,
            on_event=on_event,
            steering=steering,
        )
    except RunNeedsInputError as exc:
        status = "awaiting_input"
        record.cost_usd = spent(float(getattr(exc, "cost_usd", 0) or 0))
        full = _estimate_full_run_usd(config.option) if config.option else 0.0
        record.pending = {
            "questions": [q.model_dump() for q in exc.questions],
            "needs_approval": exc.needs_approval,
            "decision": exc.plan.decision.model_dump(mode="json") if exc.plan.decision else None,
            "estimate_usd": round(full * len(exc.plan.steps) / len(FULL_STEPS), 2),
            "can_focus": exc.plan.mode == "full",
        }
        logger.info("api_run_awaiting_input run=%s questions=%s", record.id, len(exc.questions))
        final = {"type": "needs_input", "pending": {k: v for k, v in record.pending.items() if k != "decision"}}
    except RunCancelledError as exc:
        status = "cancelled"
        record.cost_usd = spent(float(getattr(exc, "cost_usd", 0) or 0))
        progress = f"{len(record.completed)} of {len(record.plan.steps) if record.plan else '?'} steps"
        if timed_out.is_set() and not record.cancel.is_set():
            record.error = {
                "kind": "time_limit",
                "message": f"Stopped at the {limit / 60:.0f}-minute limit after {progress}. Resume continues from there.",
                "retryable": True,
            }
        else:
            record.error = {
                "kind": "cancelled",
                "message": f"Stopped after {progress}. Resume continues from there.",
                "retryable": True,
            }
        logger.info("api_run_cancelled run=%s steps_done=%s", record.id, len(record.completed))
        final = {"type": "cancelled", "error": record.error}
    except Exception as exc:  # every failure becomes a status the client can show
        status = "failed"
        record.cost_usd = spent(float(getattr(exc, "cost_usd", 0) or 0))
        record.error = _describe_error(exc)
        logger.warning("api_run_failed run=%s kind=%s", record.id, record.error["kind"])
        final = {"type": "failed", "error": record.error}
    else:
        record.report = report
        record.cost_usd = spent(report.usage.cost_usd)
        status = "done"
        final = {"type": "done", "wall_seconds": time.perf_counter() - record.started, "cost_usd": record.cost_usd}
    record.wall_seconds = time.perf_counter() - record.started
    # In this order: the final spend is in the database, then the hold on the
    # daily caps is released, and only then does anyone see the run end. A
    # client that answers the pre-flight or sends the next message the moment
    # the run ends must not meet a run that still holds its slot and its share
    # of the allowance; and at no moment does neither the spend nor the hold count.
    if record.deleted:
        _forget(record)
    else:
        _persist(record, status)
    _release(record)
    _emit(record, final, status=status)
    _persist(record)  # with the last event


def _describe_error(exc: Exception) -> dict[str, Any]:
    if isinstance(exc, AgentProviderError):
        return {"kind": f"provider_{exc.kind}", "message": str(exc), "retryable": exc.retryable}
    table = (
        (RunBudgetExceededError, "budget", "The run reached its cost cap before finishing.", False),
        (AgentRefusalError, "refusal", "The model declined part of this request. Rephrase it and run again.", False),
        (AgentTruncationError, "truncation", "One agent ran out of output length. Run again, or raise ANTHROPIC_MAX_TOKENS.", True),
        (AgentContextBudgetError, "context", "The request is too large for the model's context window.", False),
        (AgentSchemaError, "schema", "One agent returned output that did not match its format.", True),
        (ResumeMismatchError, "resume_mismatch", "A saved partial run no longer matches this request.", True),
    )
    for error_type, kind, message, retryable in table:
        if isinstance(exc, error_type):
            return {"kind": kind, "message": message, "detail": str(exc), "retryable": retryable}
    if isinstance(exc, AgentCallError):
        return {"kind": "agent", "message": str(exc), "retryable": True}
    return {"kind": "unexpected", "message": "The analysis failed unexpectedly.", "retryable": True}


def _owned(run_id: str, visitor: str) -> RunRecord:
    """The visitor's own run. Another visitor's run is reported exactly like
    a missing one, so ids cannot be probed."""
    _db()
    record = _runs.get(run_id)
    if record is None or record.deleted or record.visitor != visitor:
        raise HTTPException(404, "No run with that id.")
    return record


@app.get("/api/runs")
def list_runs(visitor: str = Depends(current_visitor)) -> list[dict[str, Any]]:
    _db()
    with _lock:
        mine = [r for r in _runs.values() if r.visitor == visitor and not r.deleted]
    return [record.summary() for record in sorted(mine, key=lambda r: r.created_at, reverse=True)]


@app.get("/api/runs/{run_id}")
def get_run(run_id: str, visitor: str = Depends(current_visitor)) -> dict[str, Any]:
    return _run_detail(_owned(run_id, visitor))


def _run_detail(record: RunRecord) -> dict[str, Any]:
    return {
        **record.summary(),
        "message": record.message,
        "request": record.request,
        "model": record.model,
        "plan": record.plan.model_dump(mode="json") if record.plan else None,
        "completed": record.completed,
        "report": record.report.model_dump(mode="json") if record.report else None,
        "error": record.error,
        "wall_seconds": record.wall_seconds,
        "events": record.events,
        "pending": {k: v for k, v in record.pending.items() if k != "decision"} if record.pending else None,
        "steering": record.steering,
    }


@app.get("/api/runs/{run_id}/events")
async def run_events(run_id: str, visitor: str = Depends(current_visitor)) -> StreamingResponse:
    record = _owned(run_id, visitor)

    async def stream():
        # A resumed or answered run starts a new attempt: replaying the previous
        # attempt's `cancelled`, `failed` or `needs_input` event would tell the
        # client the run is over.
        with _lock:
            sent = max((i for i, e in enumerate(record.events) if e.get("type") in ("resumed", "answered")), default=0)
        while True:
            with _lock:
                pending = record.events[sent:]
            for event in pending:
                yield f"data: {json.dumps(event)}\n\n"
            sent += len(pending)
            if record.status in TERMINAL and sent >= len(record.events):
                return
            await asyncio.sleep(0.4)

    return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


def _report_for_export(run_id: str, visitor: str) -> FinalConsultingReport:
    if run_id.startswith("demo:"):
        slug = run_id.removeprefix("demo:")
        for run in _demo_runs():
            if slugify(run.name) == slug:
                return run.report
        raise HTTPException(404, "No demo run with that name.")
    record = _owned(run_id, visitor)
    if record.report is None:
        raise HTTPException(409, "The run has not finished yet.")
    return record.report


def _export_allowance(request: Request) -> None:
    guards.take(client_ip(request), guards.EXPORTS)


@app.get("/api/runs/{run_id}/export.md", dependencies=[Depends(_export_allowance)])
def export_markdown(run_id: str, visitor: str = Depends(current_visitor)) -> Response:
    text = build_markdown_report(_report_for_export(run_id, visitor))
    return Response(text, media_type="text/markdown; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{run_id.replace(":", "-")}.md"'})


@app.get("/api/runs/{run_id}/export.pptx", dependencies=[Depends(_export_allowance)])
def export_pptx(run_id: str, visitor: str = Depends(current_visitor)) -> Response:
    """The deck as an editable PowerPoint file, page for page the PDF deck, so it
    needs the run's storyline as the PDF deck does."""
    from utils.pptx_exporter import PPTX_MIME_TYPE, build_pptx_report

    return _document(run_id, visitor, build_pptx_report, "deck", "pptx", PPTX_MIME_TYPE, needs_storyline=True)


@app.get("/api/runs/{run_id}/export.pdf", dependencies=[Depends(_export_allowance)])
def export_pdf(run_id: str, visitor: str = Depends(current_visitor)) -> Response:
    """The decision memo. Rendering needs Pango on the server; a
    server without it answers 503 and the Markdown export still works."""
    from utils.pdf_exporter import build_pdf_report

    return _document(run_id, visitor, build_pdf_report, "decision-memo", "pdf", "application/pdf")


@app.get("/api/runs/{run_id}/deck.pdf", dependencies=[Depends(_export_allowance)])
def export_deck_pdf(run_id: str, visitor: str = Depends(current_visitor)) -> Response:
    """The deck as a 16:9 PDF, the main client document. It needs the
    run's storyline: a run without one (a quick answer) answers 409."""
    from utils.deck_pdf_exporter import build_deck_pdf

    return _document(run_id, visitor, build_deck_pdf, "deck", "pdf", "application/pdf", needs_storyline=True)


def _document(run_id: str, visitor: str, build, kind: str, extension: str, media_type: str, *,
              needs_storyline: bool = False) -> Response:
    """Build a client document: in one of the few render slots (api/guards.py),
    or, for a recorded example, from the day's cached copy."""
    from utils.pdf_exporter import PdfUnavailableError

    report, created = _exportable(run_id, visitor, needs_storyline=needs_storyline)
    try:
        if run_id.startswith("demo:"):
            data = _demo_document(run_id, build, date.today())
        else:
            with guards.render_slot():
                data = build(report, run_id=run_id, prepared_on=created)
    except PdfUnavailableError as exc:
        raise HTTPException(503, str(exc)) from exc
    return Response(data, media_type=media_type, headers={"Content-Disposition": _attachment(report, kind, created, extension)})


@lru_cache(maxsize=64)
def _demo_document(run_id: str, build, day: date) -> bytes:
    """A recorded example's document, built once a day. Examples are the same
    for every visitor and need no cookie, so without this a public link could
    be called in a loop for a render each time. The day is part of the key
    because the document prints it."""
    report = _report_for_export(run_id, "")
    with guards.render_slot():
        return build(report, run_id=run_id, prepared_on=day)


def _exportable(run_id: str, visitor: str, *, needs_storyline: bool) -> tuple[FinalConsultingReport, date | None]:
    """The run's report and the day it was made, or 409 when it has nothing a client document can show."""
    report = _report_for_export(run_id, visitor)
    if report.conversation_reply is not None:
        raise HTTPException(409, "A chat reply has no report to export.")
    if needs_storyline and (report.deck_outline is None or not report.deck_outline.slides):
        raise HTTPException(409, "This run wrote no deck storyline; export the memo instead.")
    record = None if run_id.startswith("demo:") else _owned(run_id, visitor)
    return report, datetime.fromisoformat(record.created_at).date() if record is not None else None


def _attachment(report: FinalConsultingReport, kind: str, created: date | None, extension: str) -> str:
    day = (created or datetime.now(timezone.utc).date()).isoformat()
    return f'attachment; filename="{_file_stem(report)}_{kind}_{day}.{extension}"'


def _file_stem(report: FinalConsultingReport) -> str:
    """A short ASCII name from the decision question, for the download's file name."""
    words = re.findall(r"[a-z0-9]+", report.business_input.problem.lower())
    return "-".join(words[:6]) or "report"


# --- Static frontend (production build) ----------------------------------------------

if WEB_DIST.exists():
    app.mount("/assets", StaticFiles(directory=WEB_DIST / "assets"), name="assets")


def _frontend_file(path: str) -> Path | None:
    """The file of the built frontend that `path` names, or None.

    The route receives the path percent-decoded, so `/%2e%2e/%2e%2e/.env`
    and `/..%2f..%2f.env` both arrive as `../../.env`, and on Windows `%5c`
    arrives as a separator too. Joining that onto the build folder reached
    every file the process could read: `.env`, `state/workspace.db` (every
    visitor's runs) and `logs/`. So the request path is never joined onto a
    folder: the build's files are listed, and the path only picks one of
    them by its name. Anything else, `../` or an absolute path included,
    names no file and gets the page.
    """
    root = WEB_DIST.resolve()
    if not root.is_dir():
        return None
    files = {file.relative_to(root).as_posix(): file for file in root.rglob("*") if file.is_file()}
    return files.get(path)


# Registered whatever the build's state at import, and reading WEB_DIST per
# request, so the check above is tested with or without a local build.
@app.get("/{path:path}", include_in_schema=False)
def spa(path: str) -> FileResponse:
    index = WEB_DIST / "index.html"
    if not index.is_file():
        raise HTTPException(404, "Not Found")
    # Anything that is not a file of the build is a client-side route.
    return FileResponse(_frontend_file(path) or index, headers={"Content-Security-Policy": PAGE_CSP})
