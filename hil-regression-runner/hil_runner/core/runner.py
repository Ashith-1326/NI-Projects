"""Test execution engine: retries, timeouts, safety aborts, determinism."""
from __future__ import annotations

import hashlib
import time

from ..hardware.base import DeviceUnderTest, SafetyTrip
from .metrics import compute_metrics, downsample
from .models import CaseResult, RunResult, RunStatus, Severity, TestCase, TestSuite
from .regression import evaluate


def _seed_for(suite: str, case_id: str, firmware: str) -> int:
    # Deterministic per (suite, case) but independent of firmware, so noise
    # never masquerades as a regression between two firmware versions.
    digest = hashlib.sha256(f"{suite}:{case_id}".encode()).hexdigest()
    return int(digest[:8], 16)


class Runner:
    def __init__(self, dut: DeviceUnderTest) -> None:
        self.dut = dut

    def run_case(
        self, suite_name: str, case: TestCase, baseline: dict[str, dict[str, float]] | None,
        seed_offset: int = 0,
    ) -> CaseResult:
        start = time.monotonic()
        last_error: Exception | None = None
        for attempt in range(1, case.retries + 2):
            try:
                samples = self.dut.run_stimulus(case, seed=_seed_for(suite_name, case.id, "") + seed_offset)
                if time.monotonic() - start > case.timeout_s:
                    raise TimeoutError(f"case exceeded timeout {case.timeout_s}s")
                target = case.amplitude if case.stimulus in ("step", "dc", "ramp") else 0.0
                metrics = compute_metrics(samples, case.sample_rate_hz, target)
                severity, failures, warnings = evaluate(
                    case, metrics, (baseline or {}).get(case.id)
                )
                return CaseResult(
                    case_id=case.id, name=case.name, severity=severity, metrics=metrics,
                    failures=failures, warnings=warnings, attempts=attempt,
                    duration_s=time.monotonic() - start,
                    samples_preview=downsample(samples),
                )
            except SafetyTrip:
                raise
            except Exception as exc:  # noqa: BLE001 - retry any transient acquisition error
                last_error = exc
        return CaseResult(
            case_id=case.id, name=case.name, severity=Severity.CRITICAL, metrics={},
            failures=[f"execution error after {case.retries + 1} attempts: {last_error}"],
            attempts=case.retries + 1, duration_s=time.monotonic() - start,
        )

    def run_suite(
        self, suite: TestSuite, baseline: dict[str, dict[str, float]] | None = None,
        baseline_version: str | None = None, seed_offset: int = 0,
    ) -> RunResult:
        result = RunResult(
            suite=suite.name, firmware_version=self.dut.current_version(),
            status=RunStatus.PASSED, cases=[], baseline_version=baseline_version,
        )
        try:
            for case in suite.cases:
                result.cases.append(self.run_case(suite.name, case, baseline, seed_offset=seed_offset))
        except SafetyTrip as trip:
            result.status = RunStatus.ABORTED_SAFETY
            result.cases.append(CaseResult(
                case_id="__safety__", name="Safety interlock", severity=Severity.CRITICAL,
                metrics={}, failures=[str(trip)],
            ))
        result.finished_at = time.time()
        if result.status is RunStatus.PASSED and result.failed:
            result.status = RunStatus.FAILED
        return result
