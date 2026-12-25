"""Scheduled regression runs against the active firmware.

A station that only tests at deploy time misses drift: a degrading DUT,
a swapped cable, a thermal problem. With HIL_SCHEDULE_MINUTES set, a
background thread re-runs the suite against whatever firmware is active,
records the run like any other, and alerts (audit + webhook) when the
station regresses between deploys. Off by default; intended for the
station PC process, not serverless.
"""
from __future__ import annotations

import threading
from collections.abc import Callable

from .deployment import DeploymentManager
from .models import TestSuite


class ScheduledRunner:
    def __init__(self, manager: DeploymentManager,
                 suite_provider: Callable[[], TestSuite],
                 interval_s: float, notifier=None) -> None:
        if interval_s <= 0:
            raise ValueError("schedule interval must be positive")
        self.manager = manager
        self.suite_provider = suite_provider
        self.interval_s = float(interval_s)
        self.notifier = notifier
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_run_id: str | None = None
        self.runs_completed = 0

    def run_once(self) -> dict | None:
        """Run the suite once against active firmware; alert on regression."""
        manager = self.manager
        if manager.dut.current_version() == "unprovisioned":
            manager.store.audit("scheduled:skipped", "no active firmware")
            return None
        suite = self.suite_provider()
        baseline = manager.store.get_baseline(suite.name)
        run = manager.runner.run_suite(
            suite, baseline[1] if baseline else None,
            baseline[0] if baseline else None)
        manager.store.save_run(run)
        self.last_run_id = run.run_id
        self.runs_completed += 1
        regressed = run.failed > 0 or run.has_critical
        manager.store.audit(
            "scheduled:regression" if regressed else "scheduled:run",
            f"firmware={run.firmware_version} run={run.run_id} "
            f"passed={run.passed} failed={run.failed}")
        if regressed and self.notifier is not None:
            self.notifier.notify(
                "scheduled_regression",
                f"HIL station regression: scheduled run {run.run_id} on "
                f"{run.firmware_version} failed {run.failed} case(s).",
                firmware=run.firmware_version, run_id=run.run_id,
                failed=run.failed)
        return {"run_id": run.run_id, "firmware": run.firmware_version,
                "passed": run.passed, "failed": run.failed,
                "regressed": regressed}

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                self.run_once()
            except Exception as exc:  # noqa: BLE001 - scheduler must survive
                self.manager.store.audit("scheduled:error", str(exc))

    def start(self) -> ScheduledRunner:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, daemon=True,
                                            name="hil-scheduler")
            self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
