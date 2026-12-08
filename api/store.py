"""SQLite store for the workspace's runs.

The API keeps live runs in memory, because a running run is owned by its
thread; this store is the durable copy written at each status change, so the
history survives a restart and a visitor can delete what they no longer want.

What is stored: the request (never the API key), plan, completed steps,
report, error, events, cost and timings, plus the visitor id (a SHA-256 hash
of the visitor's cookie, not the cookie itself). Standard library only.

`DB_PATH` is a module global so tests can redirect it (tests/conftest.py).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from collections.abc import Iterable
from typing import Any

DB_PATH = Path("state/workspace.db")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    visitor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    uses_server_key INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_by_visitor ON runs (visitor, created_at);
-- Spend of deleted runs on the server key, so deleting history never resets a cap.
CREATE TABLE IF NOT EXISTS spend_ledger (
    visitor TEXT NOT NULL,
    created_at TEXT NOT NULL,
    cost_usd REAL NOT NULL
);
"""


class RunStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path or DB_PATH)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)
        self._db.commit()

    def save(self, row: dict[str, Any]) -> None:
        """Insert or replace one run. `row` holds the indexed columns plus
        `payload`, a JSON-serialisable dict with everything else."""
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO runs (id, visitor, created_at, status, uses_server_key, cost_usd, payload) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (row["id"], row["visitor"], row["created_at"], row["status"], int(row["uses_server_key"]),
                 float(row["cost_usd"] or 0), json.dumps(row["payload"], ensure_ascii=False)),
            )
            self._db.commit()

    def load_all(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, visitor, created_at, status, uses_server_key, cost_usd, payload FROM runs ORDER BY created_at"
            ).fetchall()
        out = []
        for run_id, visitor, created_at, status, server_key, cost, payload in rows:
            try:
                data = json.loads(payload)
            except json.JSONDecodeError:
                continue  # a damaged row is skipped, never fatal at startup
            out.append({"id": run_id, "visitor": visitor, "created_at": created_at, "status": status,
                        "uses_server_key": bool(server_key), "cost_usd": cost, "payload": data})
        return out

    def server_key_spend_since(
        self, since_iso: str, visitor: str | None = None, exclude_ids: Iterable[str] = ()
    ) -> float:
        """Spend on the server's key by runs created at or after `since_iso`,
        for everyone or for one visitor. Deleted runs still count: deleting
        history must not reset a spending cap, so their cost is kept in
        `spend_ledger`. `exclude_ids` leaves out runs the caller counts
        itself: the API counts a run in progress at its full cap."""
        query = "SELECT COALESCE(SUM(cost_usd), 0) FROM ({}) WHERE created_at >= ?".format(
            "SELECT id, visitor, created_at, cost_usd FROM runs WHERE uses_server_key = 1 "
            "UNION ALL SELECT NULL, visitor, created_at, cost_usd FROM spend_ledger"
        )
        args: list[Any] = [since_iso]
        if visitor is not None:
            query += " AND visitor = ?"
            args.append(visitor)
        excluded = list(exclude_ids)
        if excluded:
            query += f" AND (id IS NULL OR id NOT IN ({', '.join('?' for _ in excluded)}))"
            args.extend(excluded)
        with self._lock:
            return float(self._db.execute(query, args).fetchone()[0])

    def delete_keeping_spend(self, run_id: str, visitor: str, created_at: str, cost_usd: float,
                             uses_server_key: bool) -> None:
        """Delete a run; its spend on the server key moves to the ledger in
        the same transaction."""
        with self._lock:
            if uses_server_key and cost_usd > 0:
                self._db.execute("INSERT INTO spend_ledger (visitor, created_at, cost_usd) VALUES (?, ?, ?)",
                                 (visitor, created_at, float(cost_usd)))
            self._db.execute("DELETE FROM runs WHERE id = ?", (run_id,))
            self._db.commit()

    def prune_ledger(self, before: str) -> int:
        """Delete ledger rows created before `before` (ISO time); the daily
        caps read only the current day's."""
        with self._lock:
            deleted = self._db.execute("DELETE FROM spend_ledger WHERE created_at < ?", (before,)).rowcount
            self._db.commit()
        return deleted

    def close(self) -> None:
        with self._lock:
            self._db.close()
