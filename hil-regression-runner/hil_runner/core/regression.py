"""Regression detection: absolute limits + golden-baseline comparison."""
from __future__ import annotations

from .models import CaseResult, Severity, TestCase


def evaluate(
    case: TestCase,
    metrics: dict[str, float],
    baseline_metrics: dict[str, float] | None,
) -> tuple[Severity, list[str], list[str]]:
    """Return (severity, failures, warnings).

    A metric can fail two independent ways:
    1. Absolute limit breach  -> the DUT is out of spec, period.
    2. Baseline drift breach  -> still in spec, but it *moved* vs the golden
       firmware. This is what catches regressions before they become failures.
    Critical assertions escalate to CRITICAL, which triggers auto-rollback.
    """
    failures: list[str] = []
    warnings: list[str] = []
    worst = Severity.PASS
    rank = {Severity.PASS: 0, Severity.WARN: 1, Severity.FAIL: 2, Severity.CRITICAL: 3}

    def escalate(level: Severity) -> None:
        nonlocal worst
        if rank[level] > rank[worst]:
            worst = level

    for a in case.assertions:
        if a.metric not in metrics:
            failures.append(f"{a.metric}: metric not produced")
            escalate(Severity.FAIL)
            continue
        value = metrics[a.metric]
        breaches: list[str] = []
        # Independent checks: report BOTH an out-of-spec value and its drift
        # from the golden baseline, not just whichever fires first.
        if a.min_value is not None and value < a.min_value:
            breaches.append(f"{a.metric}={value:.4f} below min {a.min_value}")
        if a.max_value is not None and value > a.max_value:
            breaches.append(f"{a.metric}={value:.4f} above max {a.max_value}")
        if (
            a.max_delta_pct is not None
            and baseline_metrics is not None
            and a.metric in baseline_metrics
            and abs(baseline_metrics[a.metric]) > 1e-9
        ):
            delta_pct = abs(value - baseline_metrics[a.metric]) / abs(baseline_metrics[a.metric]) * 100
            if delta_pct > a.max_delta_pct:
                breaches.append(
                    f"{a.metric} regressed {delta_pct:.2f}% vs baseline "
                    f"({baseline_metrics[a.metric]:.4f} -> {value:.4f}, allowed {a.max_delta_pct}%)"
                )
            elif delta_pct > a.max_delta_pct * 0.7 and not breaches:
                warnings.append(f"{a.metric} drifted {delta_pct:.2f}% vs baseline (watch)")
                escalate(Severity.WARN)
        if breaches:
            failures.extend(breaches)
            escalate(Severity.CRITICAL if a.critical else Severity.FAIL)
    return worst, failures, warnings


def baseline_from_results(cases: list[CaseResult]) -> dict[str, dict[str, float]]:
    return {c.case_id: dict(c.metrics) for c in cases}
