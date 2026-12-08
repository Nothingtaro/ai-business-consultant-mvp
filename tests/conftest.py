"""Test-session setup.

Redirects the app logger to a throwaway directory before any test runs, so
`pytest` never appends to the real `logs/app.log`. `core/workflow.py` calls
`get_app_logger()` on every step regardless of whether the agent call itself is
stubbed, so without this every test run left fake, always-instant,
always-cache-hit log entries mixed in with real production runs - which is
exactly why the caching failure documented in AUDIT_FINDINGS.md finding C1
(every real call showed `cache_read_input_tokens=0`) went unnoticed on a casual
`grep` of the log. See finding M6.

This module is imported by pytest before test collection, and
`utils/app_logging.py` reads these three names as module globals at call time
(not as bound defaults), so reassigning them here redirects every later call
to `get_app_logger()` / `save_failed_llm_output()` for the rest of the test
session.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import core.run_state as run_state_module
import utils.app_logging as app_logging_module

_test_log_dir = Path(tempfile.mkdtemp(prefix="ai_business_consultant_test_logs_"))
app_logging_module.LOG_DIR = _test_log_dir
app_logging_module.APP_LOG_PATH = _test_log_dir / "app.log"
app_logging_module.FAILED_OUTPUT_DIR = _test_log_dir / "failed_llm_outputs"

# Every full run through `run_consulting_workflow` checkpoints to
# `core/run_state.py`, including in tests that let a run complete
# successfully (checkpoints are then cleaned up) - redirect that too, so a
# test failure between a checkpoint write and the final cleanup can never
# leave a stray file in the real `logs/run_state/`.
run_state_module.RUN_STATE_DIR = _test_log_dir / "run_state"

# The API's SQLite store (api/store.py) likewise goes to the throwaway
# directory; API tests reset it per test with the `fresh_api` helper below.
import api.store as api_store_module  # noqa: E402

api_store_module.DB_PATH = _test_log_dir / "workspace.db"


import pytest  # noqa: E402


@pytest.fixture
def api_client(monkeypatch, tmp_path):
    """A TestClient over a fresh, empty workspace: its own SQLite file, no
    runs or datasets in memory, a server key set. The client keeps the
    visitor cookie across requests, like a browser."""
    from fastapi.testclient import TestClient

    import api.guards as api_guards
    import api.main as api

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test")
    monkeypatch.setattr(api_store_module, "DB_PATH", tmp_path / "workspace.db")
    monkeypatch.setattr(api, "_store", None)
    api._runs.clear()
    api._datasets.clear()
    api_guards.reset()
    api._demo_document.cache_clear()
    api._executing.clear()
    monkeypatch.setattr(api, "_retention_checked", None)
    yield TestClient(api.app)
    # No run thread may outlive its test: a run ends by writing to this
    # test's database, which is about to close.
    deadline = time.monotonic() + 5
    while any(t.name.startswith("run-") for t in threading.enumerate()) and time.monotonic() < deadline:
        time.sleep(0.01)
    api._runs.clear()
    api._executing.clear()
    if api._store is not None:
        api._store.close()


@pytest.fixture(scope="session")
def renders():
    """Render a PDF once in a child process and skip the render tests when that
    fails: a broken native setup on Windows can crash the process instead of
    raising."""
    probe = "from utils.pdf_exporter import render_pdf; render_pdf('<p>probe</p>')"
    root = Path(__file__).resolve().parent.parent
    try:
        done = subprocess.run([sys.executable, "-c", probe], cwd=root, capture_output=True, timeout=180)
    except subprocess.TimeoutExpired:
        pytest.skip("PDF rendering probe timed out")
    if done.returncode != 0:
        reason = done.stderr.decode(errors="replace").strip().splitlines()[-1:] or [f"exit {done.returncode}"]
        pytest.skip(f"PDF rendering unavailable: {reason[0]}")
    return True
