"""SQLite persistence: runs, deployments and an append-only audit log."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from .models import RunResult

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, suite TEXT, firmware_version TEXT,
    baseline_version TEXT, status TEXT, passed INTEGER, failed INTEGER,
    started_at REAL, payload TEXT
);
CREATE TABLE IF NOT EXISTS deployments (
    id INTEGER PRIMARY KEY AUTOINCREMENT, version TEXT, action TEXT,
    reason TEXT, at REAL
);
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT, event TEXT, detail TEXT, at REAL
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY, value TEXT
);
CREATE TABLE IF NOT EXISTS baselines (
    suite TEXT PRIMARY KEY, firmware_version TEXT, payload TEXT, at REAL
);
"""


class Store:
    backend = "sqlite"

    def __init__(self, path: str | Path = "hil_runner.db") -> None:
        self.path = str(path)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def save_run(self, run: RunResult) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO runs VALUES (?,?,?,?,?,?,?,?,?)",
            (run.run_id, run.suite, run.firmware_version, run.baseline_version,
             run.status.value, run.passed, run.failed, run.started_at,
             json.dumps(run.to_dict())),
        )
        self._conn.commit()

    def history(self, limit: int = 20) -> list[dict]:
        rows = self._conn.execute(
            "SELECT run_id, suite, firmware_version, status, passed, failed, started_at "
            "FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_run(self, run_id: str) -> dict | None:
        row = self._conn.execute("SELECT payload FROM runs WHERE run_id=?", (run_id,)).fetchone()
        return json.loads(row["payload"]) if row else None

    def all_runs(self, limit: int = 100) -> list[dict]:
        rows = self._conn.execute(
            "SELECT payload FROM runs ORDER BY started_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [json.loads(r["payload"]) for r in rows]

    def save_baseline(self, suite: str, version: str, payload: dict) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO baselines VALUES (?,?,?,?)",
            (suite, version, json.dumps(payload), time.time()),
        )
        self._conn.commit()

    def get_baseline(self, suite: str) -> tuple[str, dict] | None:
        row = self._conn.execute(
            "SELECT firmware_version, payload FROM baselines WHERE suite=?", (suite,)
        ).fetchone()
        return (row["firmware_version"], json.loads(row["payload"])) if row else None

    def record_deployment(self, version: str, action: str, reason: str) -> None:
        self._conn.execute(
            "INSERT INTO deployments (version, action, reason, at) VALUES (?,?,?,?)",
            (version, action, reason, time.time()),
        )
        self.audit(f"deployment:{action}", f"{version} — {reason}")
        self._conn.commit()

    def deployments(self, limit: int = 20) -> list[dict]:
        rows = self._conn.execute(
            "SELECT version, action, reason, at FROM deployments ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def audit(self, event: str, detail: str) -> None:
        self._conn.execute(
            "INSERT INTO audit (event, detail, at) VALUES (?,?,?)", (event, detail, time.time())
        )
        self._conn.commit()

    def audit_log(self, limit: int = 50) -> list[dict]:
        rows = self._conn.execute(
            "SELECT event, detail, at FROM audit ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


    # -- kv + reset (same interface as MongoStore / MemoryStore) ----------
    def get_kv(self, key: str):
        row = self._conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return json.loads(row["value"]) if row else None

    def set_kv(self, key: str, value) -> None:
        self._conn.execute("INSERT OR REPLACE INTO kv VALUES (?,?)", (key, json.dumps(value)))
        self._conn.commit()

    def reset(self) -> None:
        for table in ("runs", "deployments", "audit", "baselines", "kv"):
            self._conn.execute(f"DELETE FROM {table}")
        self._conn.commit()
