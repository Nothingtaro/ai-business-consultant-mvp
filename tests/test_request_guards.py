"""The guards that keep one client from using up the server (api/guards.py):
request body size, the uploaded-table store, per-IP rates, and rendering.

Each test is about one way an anonymous client could exhaust memory, disk,
threads or CPU, whoever's API key the request carries.
"""

from __future__ import annotations

import time

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import api.guards as guards
import api.main as api
from core.schemas import ExecutionPlan, FinalConsultingReport, RunUsage

CSV = b"segment,revenue\na,10\nb,20\na,30\n"
MB = 1024 * 1024


def _upload(client, data: bytes = CSV, name: str = "sales.csv"):
    return client.post("/api/datasets", files={"file": (name, data, "text/csv")})


def _instant_run(input_data, config, **kwargs):
    plan = ExecutionPlan(mode="single", steps=["advisor"], layers=[["advisor"]], source="router")
    return FinalConsultingReport(business_input=input_data, execution_plan=plan, usage=RunUsage())


def _start(client, **body):
    return client.post("/api/runs", json={"problem": "A fair question", **body})


def _wait(client, run_id):
    for _ in range(200):
        if client.get(f"/api/runs/{run_id}").json()["status"] in ("done", "failed", "cancelled"):
            return
        time.sleep(0.02)
    raise AssertionError("run did not finish")


def _demo_slug(client) -> str:
    """A recorded example with a full report (a memo to export)."""
    return next(d["slug"] for d in client.get("/api/demo-runs").json() if d["mode"] == "full")


# --- Request body size ---------------------------------------------------------------


def test_a_json_body_over_the_limit_is_refused(api_client, monkeypatch):
    monkeypatch.setattr(api, "MAX_JSON_BODY_BYTES", 2000)
    response = _start(api_client, problem="x" * 5000)  # valid for the model, too large for the server
    assert response.status_code == 413
    assert not api._runs


def test_a_body_sent_without_a_length_is_cut_off_at_the_limit(api_client, monkeypatch):
    """A chunked body declares no length, so the bytes are counted as they arrive."""
    monkeypatch.setattr(api, "MAX_JSON_BODY_BYTES", 2000)

    def chunks():
        yield b'{"problem": "'
        for _ in range(100):
            yield b"x" * 100
        yield b'"}'

    response = api_client.post("/api/runs", content=chunks(), headers={"Content-Type": "application/json"})
    assert response.status_code == 413
    assert not api._runs


def test_an_upload_over_the_body_limit_is_refused_before_it_is_stored(api_client, monkeypatch):
    monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", 1000)
    monkeypatch.setattr(api, "UPLOAD_OVERHEAD_BYTES", 500)
    response = _upload(api_client, CSV + b"a,1\n" * 2000)
    assert response.status_code == 413 and "larger than" in response.json()["detail"]
    assert not api._datasets


def test_a_file_over_the_cap_but_inside_the_framing_allowance_is_refused_too(api_client, monkeypatch):
    monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", 100)
    response = _upload(api_client, CSV * 10)  # ~300 bytes: under 100 B + 64 KB of framing
    assert response.status_code == 413
    assert not api._datasets


def test_brief_fields_have_a_length_limit(api_client):
    too_long = "x" * (api.BRIEF_FIELD_CHARS + 1)
    assert _start(api_client, budget=too_long).status_code == 422
    assert _start(api_client, api_key="k" * (api.API_KEY_CHARS + 1)).status_code == 422


# --- Uploaded tables ----------------------------------------------------------------


def test_a_visitor_keeps_only_their_newest_tables(api_client):
    other = TestClient(api.app)  # another visitor, with their own cookie
    theirs = _upload(other).json()["dataset_id"]
    mine = [_upload(api_client).json()["dataset_id"] for _ in range(api.MAX_DATASETS_PER_VISITOR + 1)]
    assert mine[0] not in api._datasets
    assert all(dataset_id in api._datasets for dataset_id in mine[1:])
    assert theirs in api._datasets  # one visitor's uploads never push out another's
    assert _start(api_client, dataset_id=mine[0]).status_code == 404


def test_tables_expire(api_client, monkeypatch):
    dataset_id = _upload(api_client).json()["dataset_id"]
    monkeypatch.setattr(api, "DATASET_TTL_SECONDS", -1.0)  # every table is past its time
    assert _start(api_client, dataset_id=dataset_id).status_code == 404
    assert dataset_id not in api._datasets


def test_the_oldest_tables_leave_first_to_stay_under_the_memory_budget(api_client, monkeypatch):
    first = _upload(api_client).json()["dataset_id"]
    size = api._datasets[first].size
    assert size > 0
    monkeypatch.setenv("MAX_DATASETS_MB", str(1.5 * size / MB))  # room for one table, not two
    second = _upload(TestClient(api.app)).json()["dataset_id"]
    assert first not in api._datasets and second in api._datasets

    monkeypatch.setenv("MAX_DATASETS_MB", str(0.5 * size / MB))  # no room for even one
    assert _upload(api_client).status_code == 413


# --- Requests per client IP -----------------------------------------------------------


def test_runs_on_a_visitors_own_key_are_limited_per_ip_too(api_client, monkeypatch):
    """Their money, but each run still holds a thread and a stored record, and a
    made-up key still creates a run."""
    monkeypatch.setenv("MAX_RUNS_PER_IP_PER_HOUR", "2")
    monkeypatch.setattr(api, "run_orchestrated", _instant_run)
    for _ in range(2):
        response = _start(api_client, api_key="sk-ant-visitor")
        assert response.status_code == 202
        _wait(api_client, response.json()["run_id"])
    refused = _start(api_client, api_key="sk-ant-visitor")
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) > 0


def test_a_run_refused_by_the_demo_key_limit_does_not_use_up_the_general_one(api_client, monkeypatch):
    monkeypatch.setenv("MAX_SERVER_KEY_RUNS_PER_IP_PER_HOUR", "1")
    monkeypatch.setenv("MAX_RUNS_PER_IP_PER_HOUR", "2")
    monkeypatch.setattr(api, "run_orchestrated", _instant_run)
    first = _start(api_client)
    _wait(api_client, first.json()["run_id"])
    assert _start(api_client).status_code == 429  # the demo key's limit
    assert _start(api_client, api_key="sk-ant-visitor").status_code == 202  # the general limit's second run


def test_uploads_are_limited_per_ip(api_client, monkeypatch):
    monkeypatch.setenv("MAX_UPLOADS_PER_IP_PER_HOUR", "2")
    assert [_upload(api_client).status_code for _ in range(3)] == [200, 200, 429]


def test_downloads_are_limited_per_ip(api_client, monkeypatch):
    monkeypatch.setenv("MAX_EXPORTS_PER_IP_PER_HOUR", "2")
    slug = _demo_slug(api_client)
    codes = [api_client.get(f"/api/runs/demo:{slug}/export.md").status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_a_limit_of_zero_is_off(api_client, monkeypatch):
    monkeypatch.setenv("MAX_UPLOADS_PER_IP_PER_HOUR", "0")
    assert all(_upload(api_client).status_code == 200 for _ in range(5))


def test_idle_addresses_are_forgotten_once_the_table_is_full(monkeypatch):
    monkeypatch.setattr(guards, "MAX_TRACKED_IPS", 3)
    limit = guards.IpLimit("NO_SUCH_VARIABLE", 5, "busy", window_seconds=-1.0)  # every hit is already old
    for i in range(10):
        guards.take(f"10.0.0.{i}", limit)
    assert len(limit.hits) <= guards.MAX_TRACKED_IPS + 1


# --- Rendering ---------------------------------------------------------------------------


def test_a_recorded_examples_document_is_built_once_a_day(api_client, monkeypatch):
    import utils.pdf_exporter as pdf

    built = []

    def fake_build(report, *, run_id=None, prepared_on=None):
        built.append(prepared_on)
        return b"%PDF-stand-in"

    monkeypatch.setattr(pdf, "build_pdf_report", fake_build)
    slug = _demo_slug(api_client)
    for _ in range(3):
        response = api_client.get(f"/api/runs/demo:{slug}/export.pdf")
        assert response.status_code == 200 and response.content == b"%PDF-stand-in"
    assert len(built) == 1


def test_a_render_waits_for_a_free_slot_then_gives_up(monkeypatch):
    monkeypatch.setattr(guards, "RENDER_WAIT_SECONDS", 0.05)
    for _ in range(guards.RENDER_SLOTS):
        guards._render_slots.acquire()
    try:
        with pytest.raises(HTTPException) as excinfo:
            with guards.render_slot():
                pass
        assert excinfo.value.status_code == 503
    finally:
        for _ in range(guards.RENDER_SLOTS):
            guards._render_slots.release()
    with guards.render_slot():  # the slots are back
        pass
