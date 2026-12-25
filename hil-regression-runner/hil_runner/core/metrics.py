"""Signal metrics computed from captured time-series data."""
from __future__ import annotations

import math


def compute_metrics(samples: list[float], sample_rate_hz: int, target: float) -> dict[str, float]:
    if not samples:
        raise ValueError("no samples captured")
    n = len(samples)
    mean = sum(samples) / n
    variance = sum((x - mean) ** 2 for x in samples) / n
    std = math.sqrt(variance)
    rms = math.sqrt(sum(x * x for x in samples) / n)
    lo, hi = min(samples), max(samples)
    # Steady state = mean of the final 20% of the capture
    tail = samples[max(0, int(n * 0.8)):]
    steady = sum(tail) / len(tail)
    # Noise is measured in steady state only — std over the whole capture
    # would be dominated by the step transient, not the noise floor.
    steady_std = math.sqrt(sum((x - steady) ** 2 for x in tail) / len(tail))
    # Settling time: last instant the signal is outside a +/-2% band of steady state
    band = max(abs(steady) * 0.02, 1e-9)
    settling_idx = 0
    for i, x in enumerate(samples):
        if abs(x - steady) > band:
            settling_idx = i
    overshoot_pct = 0.0
    if abs(steady) > 0.1 * max(abs(lo), abs(hi), 1e-9):
        overshoot_pct = max(0.0, (hi - steady) / abs(steady) * 100.0) if steady > 0 else \
            max(0.0, (steady - lo) / abs(steady) * 100.0)
    # Frequency estimate via Schmitt-trigger zero crossings, so measurement
    # noise near the crossing cannot inflate the count.
    hysteresis = std * 0.3
    state = 0
    crossings = 0
    for x in samples:
        if x > mean + hysteresis and state != 1:
            crossings += 1 if state == -1 else 0
            state = 1
        elif x < mean - hysteresis and state != -1:
            crossings += 1 if state == 1 else 0
            state = -1
    duration = n / sample_rate_hz
    freq_est = (crossings / 2.0) / duration if duration > 0 else 0.0
    return {
        "mean": mean,
        "std": std,
        "rms": rms,
        "min": lo,
        "max": hi,
        "peak_to_peak": hi - lo,
        "steady_state": steady,
        "steady_state_std": steady_std,
        "steady_state_error_pct": (abs(steady - target) / abs(target) * 100.0) if target else 0.0,
        "settling_time_s": settling_idx / sample_rate_hz,
        "overshoot_pct": overshoot_pct,
        "freq_est_hz": freq_est,
        "snr_db": 20 * math.log10(abs(mean) / std) if std > 0 and mean != 0 else 0.0,
    }


def downsample(samples: list[float], points: int = 120) -> list[float]:
    if len(samples) <= points:
        return [round(x, 4) for x in samples]
    step = len(samples) / points
    return [round(samples[int(i * step)], 4) for i in range(points)]
