"""MongoDB persistence (production) + in-memory store (ephemeral stations).

Both implement the exact same interface as the SQLite `Store`, so the
deployment manager, runner and API never know which backend is underneath:

- Production / Vercel : set MONGODB_URI (MongoDB Atlas) -> MongoStore
- No database yet     : MemoryStore, so the console works immediately and
                        data becomes persistent the moment Atlas is connected.
- Local CLI / station : SQLite Store (see store.py)
"""
from __future__ import annotations

import time
from typing import Any

from .models import RunResult


class MemoryStore:
    """Process-local store for ephemeral / serverless deployments."""

    backend = "memory"

    def __init__(self) -> None:
        self._runs: dict[str, dict] = {}
        self._run_order: list[str] = []
        self._baselines: dict[str, tuple[str, dict]] = {}
        self._deployments: list[dict] = []
        self._audit: list[dict] = []
        self._kv: dict[str, Any] = {}
        self._builds: dict[str, dict] = {}

    def save_run(self, run: RunResult) -> None:
        if run.run_id not in self._runs:
            self._run_order.append(run.run_id)
        self._runs[run.run_id] = run.to_dict()

    def history(self, limit: int = 20) -> list[dict]:
        runs = sorted(self._runs.values(), key=lambda r: r["started_at"], reverse=True)
        return [{k: r[k] for k in
                 ("run_id", "suite", "firmware_version", "status",
                  "passed", "failed", "started_at")} for r in runs[:limit]]

    def get_run(self, run_id: str) -> dict | None:
        return self._runs.get(run_id)

    def all_runs(self, limit: int = 100) -> list[dict]:
        runs = sorted(self._runs.values(), key=lambda r: r["started_at"], reverse=True)
        return runs[:limit]

    def save_baseline(self, suite: str, version: str, payload: dict,
                      at: float | None = None) -> None:
        self._baselines[suite] = (version, payload)

    def get_baseline(self, suite: str) -> tuple[str, dict] | None:
        return self._baselines.get(suite)

    def record_deployment(self, version: str, action: str, reason: str,
                          at: float | None = None, triggered_by: str | None = None,
                          duration_s: float | None = None,
                          candidate_version: str | None = None) -> None:
        at = at if at is not None else time.time()
        self._deployments.append(
            {"version": version, "action": action, "reason": reason, "at": at,
             "triggered_by": triggered_by, "duration_s": duration_s,
             "candidate_version": candidate_version})
        self.audit(f"deployment:{action}", f"{version} — {reason}", at=at)

    def deployments(self, limit: int = 20) -> list[dict]:
        return sorted(self._deployments, key=lambda d: d["at"], reverse=True)[:limit]

    def audit(self, event: str, detail: str, at: float | None = None) -> None:
        self._audit.append({"event": event, "detail": detail,
                            "at": at if at is not None else time.time()})

    def audit_log(self, limit: int = 50) -> list[dict]:
        return sorted(self._audit, key=lambda a: a["at"], reverse=True)[:limit]

    def save_build(self, build: dict) -> None:
        self._builds[build["version"]] = dict(build)

    def get_build(self, version: str) -> dict | None:
        build = self._builds.get(version)
        return dict(build) if build else None

    def list_builds(self) -> list[dict]:
        return [dict(b) for b in sorted(
            self._builds.values(), key=lambda b: b.get("registered_at", 0), reverse=True)]

    def get_kv(self, key: str) -> Any:
        return self._kv.get(key)

    def set_kv(self, key: str, value: Any) -> None:
        self._kv[key] = value

    def reset(self) -> None:
        self.__init__()


class MongoStore:
    """MongoDB Atlas store. Collections: runs, baselines, deployments, audit, state."""

    backend = "mongodb"

    def __init__(self, uri: str, db_name: str = "hil_runner") -> None:
        try:
            from pymongo import MongoClient
        except ImportError as exc:
            raise RuntimeError(
                'pymongo is not installed: pip install "hil-regression-runner[api]"'
            ) from exc
        self._client = MongoClient(uri, serverSelectionTimeoutMS=5000)
        self._db = self._client[db_name]
        self._db.runs.create_index("run_id", unique=True)
        self._db.runs.create_index("started_at")

    def ping(self) -> bool:
        try:
            self._client.admin.command("ping")
            return True
        except Exception:  # noqa: BLE001 - ping must never raise
            return False

    def save_run(self, run: RunResult) -> None:
        doc = run.to_dict()
        self._db.runs.replace_one({"run_id": run.run_id}, doc, upsert=True)

    def history(self, limit: int = 20) -> list[dict]:
        cursor = self._db.runs.find(
            {}, {"_id": 0, "run_id": 1, "suite": 1, "firmware_version": 1,
                 "status": 1, "passed": 1, "failed": 1, "started_at": 1}
        ).sort("started_at", -1).limit(limit)
        return list(cursor)

    def get_run(self, run_id: str) -> dict | None:
        return self._db.runs.find_one({"run_id": run_id}, {"_id": 0})

    def all_runs(self, limit: int = 100) -> list[dict]:
        return list(self._db.runs.find({}, {"_id": 0}).sort("started_at", -1).limit(limit))

    def save_baseline(self, suite: str, version: str, payload: dict,
                      at: float | None = None) -> None:
        self._db.baselines.replace_one(
            {"suite": suite},
            {"suite": suite, "firmware_version": version, "payload": payload,
             "at": at if at is not None else time.time()},
            upsert=True,
        )

    def get_baseline(self, suite: str) -> tuple[str, dict] | None:
        doc = self._db.baselines.find_one({"suite": suite}, {"_id": 0})
        return (doc["firmware_version"], doc["payload"]) if doc else None

    def record_deployment(self, version: str, action: str, reason: str,
                          at: float | None = None, triggered_by: str | None = None,
                          duration_s: float | None = None,
                          candidate_version: str | None = None) -> None:
        at = at if at is not None else time.time()
        self._db.deployments.insert_one(
            {"version": version, "action": action, "reason": reason, "at": at,
             "triggered_by": triggered_by, "duration_s": duration_s,
             "candidate_version": candidate_version})
        self.audit(f"deployment:{action}", f"{version} — {reason}", at=at)

    def deployments(self, limit: int = 20) -> list[dict]:
        return list(self._db.deployments.find({}, {"_id": 0}).sort("at", -1).limit(limit))

    def audit(self, event: str, detail: str, at: float | None = None) -> None:
        self._db.audit.insert_one(
            {"event": event, "detail": detail,
             "at": at if at is not None else time.time()})

    def save_build(self, build: dict) -> None:
        self._db.builds.replace_one({"version": build["version"]}, dict(build), upsert=True)

    def get_build(self, version: str) -> dict | None:
        return self._db.builds.find_one({"version": version}, {"_id": 0})

    def list_builds(self) -> list[dict]:
        return list(self._db.builds.find({}, {"_id": 0}).sort("registered_at", -1))

    def audit_log(self, limit: int = 50) -> list[dict]:
        return list(self._db.audit.find({}, {"_id": 0}).sort("at", -1).limit(limit))

    def get_kv(self, key: str) -> Any:
        doc = self._db.state.find_one({"key": key}, {"_id": 0})
        return doc["value"] if doc else None

    def set_kv(self, key: str, value: Any) -> None:
        self._db.state.replace_one({"key": key}, {"key": key, "value": value}, upsert=True)

    def reset(self) -> None:
        for name in ("runs", "baselines", "deployments", "audit", "state", "builds"):
            self._db[name].delete_many({})
