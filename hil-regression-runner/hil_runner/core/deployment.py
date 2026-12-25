"""Deployment manager with automatic rollback.

State machine for every release:
    DEPLOY candidate -> run regression suite vs golden baseline
      -> PASS / WARN only  : promote to last-known-good
      -> FAIL / CRITICAL   : AUTO-ROLLBACK to last-known-good, re-verify,
                             and record the whole incident in the audit log

The last-known-good pointer is persisted atomically (write-temp + rename),
so a power loss mid-deploy can never leave the station pointing at a
half-written state — the same discipline used on production test stations.
"""
from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from ..hardware.base import DeviceUnderTest
from .models import FirmwareBundle, RunResult, TestSuite
from .regression import baseline_from_results
from .runner import Runner


@dataclass
class DeployOutcome:
    action: str  # "promoted" | "rolled_back" | "rejected_no_baseline"
    candidate_version: str
    active_version: str
    run: RunResult
    verification_run: RunResult | None = None
    reason: str = ""


class DeploymentManager:
    def __init__(self, dut: DeviceUnderTest, store, state_path: str | Path | None = None,
                 signing_key: str | None = None) -> None:
        """state_path=None stores last-known-good in the database (MongoDB /
        memory / SQLite kv) — required on serverless, where the filesystem
        is ephemeral. A path keeps the atomic-file behaviour for a station."""
        self.dut = dut
        self.store = store
        self.state_path = Path(state_path) if state_path else None
        self.runner = Runner(dut)
        # If a signing key is configured, unsigned/forged bundles never flash.
        self.signing_key = signing_key or os.environ.get("HIL_SIGNING_KEY") or None

    def _check_signature(self, bundle: FirmwareBundle) -> None:
        if self.signing_key and not bundle.verify_signature(self.signing_key):
            self.store.audit("security:signature_rejected", bundle.version)
            raise ValueError(
                f"firmware {bundle.version} has no valid HMAC signature; refusing to flash")

    # -- persisted last-known-good -------------------------------------------
    def _read_state(self) -> dict:
        if self.state_path is None:
            return self.store.get_kv("deployment_state") or {}
        if self.state_path.exists():
            return json.loads(self.state_path.read_text())
        return {}

    def _write_state(self, state: dict) -> None:
        if self.state_path is None:
            self.store.set_kv("deployment_state", state)
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.state_path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(state, fh, indent=2)
            os.replace(tmp, self.state_path)  # atomic on POSIX
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def last_known_good(self) -> FirmwareBundle | None:
        data = self._read_state().get("last_known_good")
        return FirmwareBundle.from_dict(data) if data else None

    # -- core flow ------------------------------------------------------------
    def establish_baseline(self, bundle: FirmwareBundle, suite: TestSuite) -> RunResult:
        """Flash a trusted bundle, run the suite, save it as the golden baseline."""
        self._check_signature(bundle)
        self.dut.load_firmware(bundle)
        run = self.runner.run_suite(suite)
        self.store.save_run(run)
        if run.failed:
            raise RuntimeError(
                f"baseline candidate {bundle.version} failed {run.failed} case(s); "
                "refusing to bless a failing build as golden"
            )
        self.store.save_baseline(suite.name, bundle.version, baseline_from_results(run.cases))
        state = self._read_state()
        state["last_known_good"] = bundle.to_dict()
        self._write_state(state)
        self.store.record_deployment(bundle.version, "baseline_established",
                                     f"suite={suite.name} run={run.run_id}")
        return run

    def deploy(self, candidate: FirmwareBundle, suite: TestSuite,
               rollback_on_warn: bool = False) -> DeployOutcome:
        baseline = self.store.get_baseline(suite.name)
        lkg = self.last_known_good()
        if baseline is None or lkg is None:
            raise RuntimeError("no golden baseline / last-known-good; run establish_baseline first")
        baseline_version, baseline_metrics = baseline

        self._check_signature(candidate)
        self.store.audit("deploy:start", f"candidate={candidate.version} baseline={baseline_version}")
        self.dut.load_firmware(candidate)  # checksum verified inside the HAL
        run = self.runner.run_suite(suite, baseline_metrics, baseline_version)
        self.store.save_run(run)

        regressed = run.has_critical or run.failed > 0 or (
            rollback_on_warn and any(c.warnings for c in run.cases)
        )
        if not regressed:
            state = self._read_state()
            state["last_known_good"] = candidate.to_dict()
            self._write_state(state)
            self.store.record_deployment(candidate.version, "promoted",
                                         f"suite={suite.name} run={run.run_id} all green")
            return DeployOutcome("promoted", candidate.version, candidate.version, run,
                                 reason="regression suite passed")

        # ---- AUTO-ROLLBACK ----
        failed_cases = [c.case_id for c in run.cases if c.failures]
        reason = f"regression in {failed_cases} (run {run.run_id}); rolling back to {lkg.version}"
        self.store.audit("rollback:start", reason)
        self.dut.load_firmware(lkg)
        verification = self.runner.run_suite(suite, baseline_metrics, baseline_version)
        self.store.save_run(verification)
        self.store.record_deployment(
            lkg.version, "auto_rollback",
            f"{reason}; verification run {verification.run_id} "
            f"{'PASSED' if not verification.failed else 'FAILED'}",
        )
        return DeployOutcome("rolled_back", candidate.version, lkg.version, run,
                             verification_run=verification, reason=reason)

    def manual_rollback(self, suite: TestSuite) -> DeployOutcome:
        lkg = self.last_known_good()
        if lkg is None:
            raise RuntimeError("nothing to roll back to")
        baseline = self.store.get_baseline(suite.name)
        self.dut.load_firmware(lkg)
        run = self.runner.run_suite(
            suite, baseline[1] if baseline else None, baseline[0] if baseline else None
        )
        self.store.save_run(run)
        self.store.record_deployment(lkg.version, "manual_rollback", f"run={run.run_id}")
        return DeployOutcome("rolled_back", lkg.version, lkg.version, run,
                             reason="manual rollback requested")
