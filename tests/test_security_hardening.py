"""Response headers, the client address behind a proxy, run ids, retention
and secrets in repr. Offline: the orchestrator is a scripted stand-in."""

from __future__ import annotations

import os
import time
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

import api.main as api
import core.run_state as run_state_module
from api.headers import PAGE_CSP
from core.config import AppConfig
from core.schemas import ExecutionPlan, FinalConsultingReport, RunUsage


def _instant_run(input_data, config, **kwargs):
    plan = ExecutionPlan(mode="single", steps=["advisor"], layers=[["advisor"]], source="router")
    return FinalConsultingReport(business_input=input_data, execution_plan=plan, usage=RunUsage())


def _wait(client, run_id):
    for _ in range(200):
        body = client.get(f"/api/runs/{run_id}").json()
        if body["status"] in ("done", "failed"):
            return body
        time.sleep(0.02)
    raise AssertionError("run did not finish")


def _start(client, problem, **extra):
    response = client.post("/api/runs", json={"problem": problem, **extra})
    assert response.status_code == 202, response.text
    run_id = response.json()["run_id"]
    _wait(client, run_id)
    return run_id


# --- Headers ---------------------------------------------------------------------------


def test_api_responses_carry_the_security_headers(api_client):
    response = api_client.get("/api/meta")
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "no-store"
    assert "strict-transport-security" not in response.headers  # plain http


def test_a_refused_request_carries_them_too(api_client):
    response = api_client.post("/api/runs", content=b"x" * (api.MAX_JSON_BODY_BYTES + 1),
                               headers={"content-type": "application/json"})
    assert response.status_code == 413
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"


def test_hsts_is_sent_only_over_https(api_client):
    secure = TestClient(api.app, base_url="https://testserver")
    assert secure.get("/api/meta").headers["strict-transport-security"].startswith("max-age=31536000")


def test_a_response_keeps_a_cache_header_it_sets(api_client, monkeypatch):
    monkeypatch.setattr(api, "run_orchestrated", _instant_run)
    run_id = _start(api_client, "Should we enter the Thai market?")
    events = api_client.get(f"/api/runs/{run_id}/events")
    assert events.headers["cache-control"] == "no-cache"  # the stream's own, not replaced
    assert events.headers["x-content-type-options"] == "nosniff"


@pytest.fixture
def built_frontend(tmp_path, monkeypatch):
    dist = tmp_path / "web" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>workspace</title>", encoding="utf-8")
    monkeypatch.setattr(api, "WEB_DIST", dist)
    return dist


def test_the_page_carries_a_content_security_policy(api_client, built_frontend):
    for path in ("/", "/chat/R-ABC123"):
        response = api_client.get(path)
        assert response.headers["content-security-policy"] == PAGE_CSP
        assert response.headers["x-frame-options"] == "DENY"
        assert "cache-control" not in response.headers or response.headers["cache-control"] != "no-store"
    assert "'unsafe-inline'" not in PAGE_CSP and "'unsafe-eval'" not in PAGE_CSP
    assert "frame-ancestors 'none'" in PAGE_CSP


# --- Client address --------------------------------------------------------------------


def test_forwarded_for_is_never_read_by_the_app(api_client, monkeypatch):
    """Without a trusted proxy in front, every request is the socket's peer,
    whatever X-Forwarded-For says."""
    monkeypatch.setenv("MAX_SERVER_KEY_RUNS_PER_IP_PER_HOUR", "1")
    monkeypatch.setenv("TRUST_PROXY_HEADERS", "1")  # the old switch does nothing now
    monkeypatch.setattr(api, "run_orchestrated", _instant_run)
    _start(api_client, "First")
    spoofed = api_client.post("/api/runs", json={"problem": "Second"}, headers={"X-Forwarded-For": "2.2.2.2"})
    assert spoofed.status_code == 429


def test_behind_a_trusted_proxy_the_address_is_the_one_the_proxy_saw(api_client, monkeypatch):
    """uvicorn's proxy middleware, as `--proxy-headers` with FORWARDED_ALLOW_IPS
    set to the proxy, reads the chain from the right: an address the client
    put in front of the proxy's entry never counts."""
    monkeypatch.setenv("MAX_SERVER_KEY_RUNS_PER_IP_PER_HOUR", "1")
    monkeypatch.setattr(api, "run_orchestrated", _instant_run)
    proxied = TestClient(ProxyHeadersMiddleware(api.app, trusted_hosts="testclient"))

    first = proxied.post("/api/runs", json={"problem": "First"}, headers={"X-Forwarded-For": "1.1.1.1"})
    assert first.status_code == 202
    _wait(proxied, first.json()["run_id"])
    # The same client again, pretending to be someone else in front.
    spoofed = proxied.post("/api/runs", json={"problem": "Second"}, headers={"X-Forwarded-For": "9.9.9.9, 1.1.1.1"})
    assert spoofed.status_code == 429
    other = proxied.post("/api/runs", json={"problem": "Third"}, headers={"X-Forwarded-For": "3.3.3.3"})
    assert other.status_code == 202
    _wait(proxied, other.json()["run_id"])


def test_behind_a_tls_proxy_the_cookie_is_secure_and_hsts_is_sent(api_client):
    proxied = TestClient(ProxyHeadersMiddleware(api.app, trusted_hosts="testclient"))
    response = proxied.get("/api/threads", headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "1.1.1.1"})
    assert "secure" in response.headers["set-cookie"].lower()
    assert "strict-transport-security" in response.headers
    # An untrusted peer cannot claim https.
    direct = TestClient(api.app).get("/api/threads", headers={"X-Forwarded-Proto": "https"})
    assert "secure" not in direct.headers["set-cookie"].lower()
    assert "strict-transport-security" not in direct.headers


# --- Run ids ---------------------------------------------------------------------------


def test_run_ids_carry_48_random_bits_and_never_repeat_a_live_one(api_client, monkeypatch):
    monkeypatch.setattr(api, "run_orchestrated", _instant_run)
    run_id = _start(api_client, "Anything at all")
    assert run_id.startswith("R-") and len(run_id) == 2 + 12

    draws = iter([run_id[2:].lower(), "00aa11bb22cc"])
    monkeypatch.setattr(api.secrets, "token_hex", lambda n: next(draws))
    assert api._new_run_id() == "R-00AA11BB22CC"


# --- Retention -------------------------------------------------------------------------


def _age(run_id: str, days: float, cost: float = 0.0) -> None:
    record = api._runs[run_id]
    record.created_at = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="microseconds")
    record.cost_usd = cost
    api._persist(record)


def _old_file(path, days: float) -> None:
    path.write_text("{}", encoding="utf-8")
    then = time.time() - days * 86_400
    os.utime(path, (then, then))


def test_retention_deletes_whole_conversations_past_the_limit(api_client, monkeypatch, tmp_path):
    monkeypatch.setattr(api, "run_orchestrated", _instant_run)
    monkeypatch.setattr(run_state_module, "RUN_STATE_DIR", tmp_path)
    old = _start(api_client, "An old question")
    kept_first = _start(api_client, "An old thread with a recent follow-up")
    kept_follow_up = _start(api_client, "And a follow-up", thread_id=kept_first)
    recent = _start(api_client, "A recent question")
    _age(old, 40, cost=0.25)
    _age(kept_first, 40)

    orphan = tmp_path / "api-R-000000000000.json"
    _old_file(orphan, 40)
    kept_checkpoint = tmp_path / f"{api._runs[kept_first].core_run_id}.json"
    _old_file(kept_checkpoint, 40)
    eval_checkpoint = tmp_path / "eval-run.json"
    _old_file(eval_checkpoint, 40)
    old_checkpoint = tmp_path / f"{api._runs[old].core_run_id}.json"
    old_checkpoint.write_text("{}", encoding="utf-8")

    store = api._db()
    assert api._apply_retention() == 1
    assert old not in api._runs and api_client.get(f"/api/runs/{old}").status_code == 404
    assert {kept_first, kept_follow_up, recent} <= set(api._runs)
    assert {row["id"] for row in store.load_all()} == {kept_first, kept_follow_up, recent}
    # Its checkpoint and the orphan go; a kept run's and the eval scripts' stay.
    assert not old_checkpoint.exists() and not orphan.exists()
    assert kept_checkpoint.exists() and eval_checkpoint.exists()
    # Its spend went to the ledger and, older than any daily cap reads, was pruned.
    assert store.server_key_spend_since("2000-01-01T00:00:00+00:00") == 0


def test_retention_keeps_a_conversation_that_is_working(api_client, monkeypatch):
    monkeypatch.setattr(api, "run_orchestrated", _instant_run)
    run_id = _start(api_client, "An old question")
    _age(run_id, 40)
    api._runs[run_id].status = "running"
    assert api._apply_retention() == 0
    assert run_id in api._runs
    api._runs[run_id].status = "done"


def test_retention_keeps_todays_spend_and_can_be_turned_off(api_client, monkeypatch):
    monkeypatch.setattr(api, "run_orchestrated", _instant_run)
    store = api._db()
    today = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    store.delete_keeping_spend("R-GONE", "visitor", today, 0.5, True)
    run_id = _start(api_client, "An old question")
    _age(run_id, 40)

    monkeypatch.setenv("RUN_RETENTION_DAYS", "0")
    assert api._apply_retention() == 0 and run_id in api._runs
    monkeypatch.setenv("RUN_RETENTION_DAYS", "30")
    assert api._apply_retention() == 1
    assert store.server_key_spend_since(api._day_start_iso()) == pytest.approx(0.5)


def test_retention_runs_at_most_once_an_hour(api_client, monkeypatch):
    calls = []
    monkeypatch.setattr(api, "_apply_retention", lambda: calls.append(1) or 0)
    api_client.get("/api/threads")
    api_client.get("/api/threads")
    assert calls == [1]
    monkeypatch.setattr(api, "_retention_checked", time.monotonic() - api.RETENTION_CHECK_SECONDS - 1)
    api_client.get("/api/threads")
    assert calls == [1, 1]


def test_a_retention_failure_does_not_fail_the_request(api_client, monkeypatch):
    def broken():
        raise OSError("disk unavailable")

    monkeypatch.setattr(api, "_apply_retention", broken)
    assert api_client.get("/api/threads").status_code == 200


# --- Secrets ---------------------------------------------------------------------------


def test_the_api_key_is_not_in_a_configs_repr():
    config = AppConfig(api_key="sk-ant-secret-value")
    assert "sk-ant-secret-value" not in repr(config)
    assert config.api_key == "sk-ant-secret-value"
