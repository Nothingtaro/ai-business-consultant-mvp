"""The HTTP layer over the orchestrator, offline: the orchestrator is replaced
with a scripted stand-in, so no test calls the model."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

import api.main as api
from core.schemas import ExecutionPlan, FinalConsultingReport, RunUsage
from tests.test_workflow_smoke import business_input  # noqa: F401
from utils.llm_client import AgentProviderError


@pytest.fixture
def client(api_client):
    return api_client


def _wait(client, run_id):
    for _ in range(100):
        body = client.get(f"/api/runs/{run_id}").json()
        if body["status"] in ("done", "failed"):
            return body
        time.sleep(0.02)
    raise AssertionError("run did not finish")


def test_meta_lists_models_and_modes(client):
    body = client.get("/api/meta").json()
    assert "claude-haiku-5-5" in [m["id"] for m in body["models"]]
    assert body["modes"] == ["auto", "quick", "focused", "full"]


def test_a_run_streams_plan_and_steps_then_returns_the_report(client, monkeypatch, business_input):
    def fake_run(input_data, config, *, plan_callback, progress_callback, **kwargs):
        plan = ExecutionPlan(mode="single", steps=["advisor"], layers=[["advisor"]], source="router")
        plan_callback(plan)
        progress_callback("advisor", "Direct Answer", None, 1, 1)
        return FinalConsultingReport(business_input=input_data, execution_plan=plan, usage=RunUsage())

    monkeypatch.setattr(api, "run_orchestrated", fake_run)
    run_id = client.post("/api/runs", json={"problem": "What is good SaaS churn?", "api_key": "sk-ant-visitor"}).json()["run_id"]
    body = _wait(client, run_id)
    assert body["status"] == "done"
    assert body["plan"]["steps"] == ["advisor"]
    assert body["report"]["execution_plan"]["mode"] == "single"
    assert "api_key" not in body["request"]  # the visitor's key is never stored or returned
    events = client.get(f"/api/runs/{run_id}/events").text
    assert '"type": "plan"' in events and '"type": "done"' in events


def test_a_provider_failure_becomes_a_typed_error(client, monkeypatch):
    def failing(*args, **kwargs):
        raise AgentProviderError("bad key", kind="auth", retryable=False)

    monkeypatch.setattr(api, "run_orchestrated", failing)
    run_id = client.post("/api/runs", json={"problem": "Anything at all"}).json()["run_id"]
    body = _wait(client, run_id)
    assert body["status"] == "failed"
    assert body["error"]["kind"] == "provider_auth" and body["error"]["retryable"] is False


def test_bad_mode_and_missing_dataset_are_rejected(client):
    assert client.post("/api/runs", json={"problem": "abc", "mode": "turbo"}).status_code == 400
    assert client.post("/api/runs", json={"problem": "abc", "dataset_id": "nope"}).status_code == 404


def test_upload_profiles_a_csv(client):
    csv = b"segment,revenue\na,10\nb,20\na,30\n"
    body = client.post("/api/datasets", files={"file": ("sales.csv", csv, "text/csv")}).json()
    assert body["profile"]["row_count"] == 3
    assert client.post("/api/datasets", files={"file": ("notes.txt", b"x", "text/plain")}).status_code == 400


# --- Static frontend ----------------------------------------------------------------


@pytest.fixture
def built_frontend(tmp_path, monkeypatch):
    """A stand-in for web/dist, with a private file two levels above it, where
    the project's .env and state/workspace.db sit relative to the real build."""
    dist = tmp_path / "project" / "web" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>workspace</title>", encoding="utf-8")
    (dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    (tmp_path / "project" / "secret.txt").write_text("PRIVATE-VALUE", encoding="utf-8")
    monkeypatch.setattr(api, "WEB_DIST", dist)
    return dist


def test_the_frontend_serves_its_own_files_and_falls_back_to_index(client, built_frontend):
    assert client.get("/favicon.svg").text == "<svg/>"
    assert "workspace" in client.get("/").text
    assert "workspace" in client.get("/chat/R-ABC123").text  # client-side route


@pytest.mark.parametrize("path", [
    "/%2e%2e/%2e%2e/secret.txt",  # dots encoded
    "/..%2f..%2fsecret.txt",       # slashes encoded
    "/..%5c..%5csecret.txt",       # backslashes: a separator on Windows
])
def test_no_url_reads_a_file_outside_the_build(client, built_frontend, path):
    """The request path arrives percent-decoded, so each of these reaches the
    route as `../../secret.txt`. Before the fix all three returned the file."""
    response = client.get(path)
    assert "PRIVATE-VALUE" not in response.text
    assert "workspace" in response.text  # treated as an unknown client route


def test_an_absolute_path_never_resolves_outside_the_build(built_frontend):
    secret = built_frontend.parent.parent / "secret.txt"
    assert api._frontend_file(str(secret)) is None
    assert api._frontend_file("../../secret.txt") is None
    assert api._frontend_file("") is None  # the folder itself is not a file
    assert api._frontend_file("favicon.svg") == (built_frontend / "favicon.svg").resolve()


def test_without_a_build_the_frontend_routes_are_not_found(client, tmp_path, monkeypatch):
    monkeypatch.setattr(api, "WEB_DIST", tmp_path / "no-build")
    assert client.get("/").status_code == 404
    assert client.get("/%2e%2e/%2e%2e/requirements.txt").status_code == 404
