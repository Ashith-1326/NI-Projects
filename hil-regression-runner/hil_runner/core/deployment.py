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
import time
from dataclasses import dataclass
from pathlib import Path

from ..hardware.base import DeviceUnderTest
from .flasher import Flasher, FlashError
from .models import CaseResult, FirmwareBundle, RunResult, RunStatus, Severity, TestSuite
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
                 signing_key: str | None = None, flasher: Flasher | None = None,
                 notifier=None) -> None:
        """state_path=None stores last-known-good in the database (MongoDB /
        memory / SQLite kv) — required on serverless, where the filesystem
        is ephemeral. A path keeps the atomic-file behaviour for a station."""
        self.dut = dut
        self.store = store
        self.state_path = Path(state_path) if state_path else None
        self.runner = Runner(dut)
        # If a signing key is configured, unsigned/forged bundles never flash.
        self.signing_key = signing_key or os.environ.get("HIL_SIGNING_KEY") or None
        # Optional real-world hooks: external flasher + webhook alerts.
        self.flasher = flasher
        self.notifier = notifier

    def _check_signature(self, bundle: FirmwareBundle) -> None:
        if self.signing_key and not bundle.verify_signature(self.signing_key):
            self.store.audit("security:signature_rejected", bundle.version)
            raise ValueError(
                f"firmware {bundle.version} has no valid HMAC signature; refusing to flash")

    def _notify(self, event: str, text: str, **fields) -> None:
        if self.notifier is not None:
            self.notifier.notify(event, text, **fields)

    def _flash(self, bundle: FirmwareBundle) -> None:
        """Flash via the external tool when configured, then load the DUT.

        Raises FlashError (audited) when the vendor tool fails; callers
        decide whether that aborts (baseline) or rolls back (deploy)."""
        if self.flasher is not None:
            # Command template may contain paths/secrets and the audit log
            # is publicly readable — record the event, not the command.
            self.store.audit("flash:start", bundle.version)
            try:
                result = self.flasher.flash(bundle)
            except FlashError as exc:
                self.store.audit("flash:failed", str(exc))
                self._notify("flash_failed",
                             f"HIL flash failed for {bundle.version}: {exc}",
                             firmware=bundle.version)
                raise
            tail = result.output[-300:] if result.output else "(no output)"
            self.store.audit("flash:ok",
                             f"{bundle.version} in {result.duration_s:.1f}s: {tail}")
        self.dut.load_firmware(bundle)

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
    def establish_baseline(self, bundle: FirmwareBundle, suite: TestSuite,
                           triggered_by: str | None = None) -> RunResult:
        """Flash a trusted bundle, run the suite, save it as the golden baseline."""
        self._check_signature(bundle)
        try:
            self._flash(bundle)
        except FlashError as exc:
            raise RuntimeError(f"baseline flash failed: {exc}") from exc
        started = time.monotonic()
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
        self.store.record_deployment(
            bundle.version, "baseline_established",
            f"suite={suite.name} run={run.run_id}",
            triggered_by=triggered_by, duration_s=time.monotonic() - started,
            candidate_version=bundle.version)
        self._notify("baseline_established",
                     f"HIL golden baseline established: {bundle.version} "
                     f"(suite {suite.name}, run {run.run_id}).",
                     firmware=bundle.version, run_id=run.run_id)
        return run

    def deploy(self, candidate: FirmwareBundle, suite: TestSuite,
               rollback_on_warn: bool = False,
               triggered_by: str | None = None) -> DeployOutcome:
        started = time.monotonic()
        baseline = self.store.get_baseline(suite.name)
        lkg = self.last_known_good()
        if baseline is None or lkg is None:
            raise RuntimeError("no golden baseline / last-known-good; run establish_baseline first")
        baseline_version, baseline_metrics = baseline

        self._check_signature(candidate)
        self.store.audit("deploy:start", f"candidate={candidate.version} baseline={baseline_version}")
        try:
            self._flash(candidate)  # checksum verified inside the HAL
        except FlashError as exc:
            # A build that cannot even flash must never be promoted:
            # restore last-known-good and verify, exactly like a regression.
            reason = f"flash failed for {candidate.version}: {exc}; rolling back to {lkg.version}"
            self.store.audit("rollback:start", reason)
            self._flash(lkg)
            verification = self.runner.run_suite(suite, baseline_metrics, baseline_version)
            self.store.save_run(verification)
            failed_run = RunResult(
                suite=suite.name, firmware_version=candidate.version,
                status=RunStatus.FAILED, baseline_version=baseline_version,
                cases=[CaseResult(case_id="__flash__", name="External flasher",
                                  severity=Severity.CRITICAL, metrics={},
                                  failures=[str(exc)])])
            self.store.save_run(failed_run)
            self.store.record_deployment(
                lkg.version, "auto_rollback",
                f"{reason}; verification run {verification.run_id}",
                triggered_by=triggered_by, duration_s=time.monotonic() - started,
                candidate_version=candidate.version)
            self._notify("auto_rollback",
                         f"HIL auto-rollback: {candidate.version} failed to flash; "
                         f"station restored to {lkg.version}.",
                         firmware=candidate.version, active=lkg.version)
            return DeployOutcome("rolled_back", candidate.version, lkg.version,
                                 failed_run, verification_run=verification,
                                 reason=reason)
        run = self.runner.run_suite(suite, baseline_metrics, baseline_version)
        self.store.save_run(run)

        regressed = run.has_critical or run.failed > 0 or (
            rollback_on_warn and any(c.warnings for c in run.cases)
        )
        if not regressed:
            state = self._read_state()
            state["last_known_good"] = candidate.to_dict()
            self._write_state(state)
            self.store.record_deployment(
                candidate.version, "promoted",
                f"suite={suite.name} run={run.run_id} all green",
                triggered_by=triggered_by, duration_s=time.monotonic() - started,
                candidate_version=candidate.version)
            self._notify("promoted",
                         f"HIL promotion: {candidate.version} passed {suite.name} "
                         f"and is now last-known-good (run {run.run_id}).",
                         firmware=candidate.version, run_id=run.run_id)
            return DeployOutcome("promoted", candidate.version, candidate.version, run,
                                 reason="regression suite passed")

        # ---- AUTO-ROLLBACK ----
        failed_cases = [c.case_id for c in run.cases if c.failures]
        reason = f"regression in {failed_cases} (run {run.run_id}); rolling back to {lkg.version}"
        self.store.audit("rollback:start", reason)
        self._flash(lkg)
        verification = self.runner.run_suite(suite, baseline_metrics, baseline_version)
        self.store.save_run(verification)
        self.store.record_deployment(
            lkg.version, "auto_rollback",
            f"{reason}; verification run {verification.run_id} "
            f"{'PASSED' if not verification.failed else 'FAILED'}",
            triggered_by=triggered_by, duration_s=time.monotonic() - started,
            candidate_version=candidate.version,
        )
        self._notify("auto_rollback",
                     f"HIL auto-rollback: {candidate.version} regressed "
                     f"({', '.join(failed_cases)}); station restored to {lkg.version} "
                     f"and verification {'passed' if not verification.failed else 'FAILED'}.",
                     firmware=candidate.version, active=lkg.version,
                     run_id=run.run_id)
        return DeployOutcome("rolled_back", candidate.version, lkg.version, run,
                             verification_run=verification, reason=reason)

    def manual_rollback(self, suite: TestSuite,
                        triggered_by: str | None = None) -> DeployOutcome:
        started = time.monotonic()
        lkg = self.last_known_good()
        if lkg is None:
            raise RuntimeError("nothing to roll back to")
        baseline = self.store.get_baseline(suite.name)
        self._flash(lkg)
        run = self.runner.run_suite(
            suite, baseline[1] if baseline else None, baseline[0] if baseline else None
        )
        self.store.save_run(run)
        self.store.record_deployment(
            lkg.version, "manual_rollback", f"run={run.run_id}",
            triggered_by=triggered_by, duration_s=time.monotonic() - started,
            candidate_version=lkg.version)
        self._notify("manual_rollback",
                     f"HIL manual rollback to {lkg.version} (run {run.run_id}).",
                     firmware=lkg.version, run_id=run.run_id)
        return DeployOutcome("rolled_back", lkg.version, lkg.version, run,
                             reason="manual rollback requested")
