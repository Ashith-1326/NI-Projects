"""Quality analytics: repeatability / process capability (Cpk) and SPC trends.

This is the language of production test engineering at NI / Emerson:
a single passing run proves little — what matters is whether the station
+ DUT process is *capable* (Cpk >= 1.33) and *stable* over time (SPC).

Repeatability study: run the suite N times with varying measurement-noise
seeds (firmware fixed), then for every metric with spec limits compute
mean, sigma and Cpk = min((USL-mean)/3σ, (mean-LSL)/3σ).
"""
from __future__ import annotations

import random
import statistics

from .models import TestSuite
from .runner import Runner


def cpk(mean: float, sigma: float, lsl: float | None, usl: float | None) -> float | None:
    if sigma <= 0:
        return None  # perfectly repeatable; report separately, never divide by zero
    candidates = []
    if usl is not None:
        candidates.append((usl - mean) / (3 * sigma))
    if lsl is not None:
        candidates.append((mean - lsl) / (3 * sigma))
    return min(candidates) if candidates else None


def capability_verdict(value: float | None) -> str:
    if value is None:
        return "PERFECTLY_REPEATABLE"
    if value >= 1.67:
        return "EXCELLENT"
    if value >= 1.33:
        return "CAPABLE"
    if value >= 1.0:
        return "MARGINAL"
    return "NOT_CAPABLE"


def repeatability_study(runner: Runner, suite: TestSuite, repetitions: int = 30) -> dict:
    """Run the suite repeatedly (noise varies, firmware fixed) and grade Cpk."""
    if not 5 <= repetitions <= 200:
        raise ValueError("repetitions must be between 5 and 200")
    collected: dict[str, dict[str, list[float]]] = {}
    # Model a DUT population + station variation, not just measurement noise:
    # unit-to-unit gain/offset/tau spread is what actually limits Cpk in
    # production. Simulator-only; on real hardware the population is physical.
    dut = runner.dut
    base_params = dict(getattr(dut, "_params", {}))
    rng = random.Random(42)
    try:
        for rep in range(repetitions):
            if base_params:
                dut._params = {
                    **base_params,
                    "gain": base_params["gain"] * rng.gauss(1.0, 0.006),
                    "offset": base_params["offset"] + rng.gauss(0.0, 0.003),
                    "time_constant_s": base_params["time_constant_s"] * rng.gauss(1.0, 0.03),
                    "noise_std": base_params["noise_std"] * abs(rng.gauss(1.0, 0.15)),
                }
            run = runner.run_suite(suite, seed_offset=rep * 7919)
            for case in run.cases:
                for metric, value in case.metrics.items():
                    collected.setdefault(case.case_id, {}).setdefault(metric, []).append(value)
    finally:
        if base_params:
            dut._params = base_params

    rows = []
    for case in suite.cases:
        for assertion in case.assertions:
            values = collected.get(case.id, {}).get(assertion.metric, [])
            if len(values) < 2:
                continue
            mean = statistics.fmean(values)
            sigma = statistics.pstdev(values)
            value = cpk(mean, sigma, assertion.min_value, assertion.max_value)
            rows.append({
                "case_id": case.id,
                "metric": assertion.metric,
                "lsl": assertion.min_value,
                "usl": assertion.max_value,
                "mean": mean,
                "sigma": sigma,
                "min": min(values),
                "max": max(values),
                "cpk": value,
                "verdict": capability_verdict(value),
                "critical": assertion.critical,
            })
    graded = [r["cpk"] for r in rows if r["cpk"] is not None]
    return {
        "suite": suite.name,
        "firmware_version": runner.dut.current_version(),
        "repetitions": repetitions,
        "worst_cpk": min(graded) if graded else None,
        "overall_verdict": capability_verdict(min(graded)) if graded else "PERFECTLY_REPEATABLE",
        "rows": rows,
    }


def trend_series(runs: list[dict], case_id: str, metric: str,
                 baseline_value: float | None = None) -> dict:
    """SPC-style series of one metric across stored runs (oldest → newest)."""
    points = []
    for run in reversed(runs):  # stores return newest first
        for case in run.get("cases", []):
            if case["case_id"] == case_id and metric in case.get("metrics", {}):
                value = case["metrics"][metric]
                points.append({
                    "run_id": run["run_id"],
                    "firmware_version": run["firmware_version"],
                    "status": run["status"],
                    "started_at": run["started_at"],
                    "value": value,
                    "drift_pct": (abs(value - baseline_value) / abs(baseline_value) * 100
                                  if baseline_value else None),
                })
    values = [p["value"] for p in points]
    control = None
    if len(values) >= 3:
        mean = statistics.fmean(values)
        sigma = statistics.pstdev(values)
        control = {"mean": mean, "sigma": sigma,
                   "ucl": mean + 3 * sigma, "lcl": mean - 3 * sigma}
    return {"case_id": case_id, "metric": metric, "baseline_value": baseline_value,
            "points": points, "control_limits": control,
            "out_of_control": [p["run_id"] for p in points
                               if control and not control["lcl"] <= p["value"] <= control["ucl"]]}
