"""Physics-based DUT simulator.

Models a first-order system (motor drive / power stage / sensor front-end)
with gain, offset, time constant, saturation, thermal drift and noise.
Firmware bundles change these parameters, which is exactly how a bad
firmware release creates a measurable regression on real hardware — so the
full deploy -> test -> detect -> rollback loop is demonstrable anywhere,
with deterministic seeds for reproducible CI.
"""
from __future__ import annotations

import math
import random

from ..core.models import FirmwareBundle, TestCase
from .base import SafetyTrip

DEFAULT_PARAMS = {
    "gain": 1.0,
    "offset": 0.0,
    "time_constant_s": 0.05,
    "noise_std": 0.002,
    "saturation": 10.0,
    "thermal_drift_per_s": 0.0,
    "temperature_c": 42.0,
}

# Safety interlocks (mirrors a real station: over-current / over-temp abort)
MAX_TEMPERATURE_C = 95.0
MAX_OUTPUT = 12.0


class SimulatedDAQ:
    """Simulated NI-DAQ-style analog output -> DUT -> analog input loop."""

    def __init__(self, params: dict[str, float] | None = None) -> None:
        self._params = {**DEFAULT_PARAMS, **(params or {})}
        self._version = "unprovisioned"

    def load_firmware(self, bundle: FirmwareBundle) -> None:
        if not bundle.verify():
            raise ValueError(f"checksum mismatch for firmware {bundle.version}; refusing to flash")
        self._params = {**DEFAULT_PARAMS, **bundle.params}
        self._version = bundle.version

    def current_version(self) -> str:
        return self._version

    def health(self) -> dict:
        return {
            "backend": "simulated-daq",
            "connection": "simulated",
            "simulated": True,
            "identity": "Simulated DUT (physics model, no hardware attached)",
            "firmware": self._version,
            "temperature_c": self._params["temperature_c"],
            "params": dict(self._params),
        }

    def run_stimulus(self, case: TestCase, seed: int) -> list[float]:
        p = self._params
        if p["temperature_c"] > MAX_TEMPERATURE_C:
            raise SafetyTrip(
                f"over-temperature interlock: {p['temperature_c']:.1f}C > {MAX_TEMPERATURE_C}C"
            )
        rng = random.Random(seed)
        n = max(1, int(case.duration_s * case.sample_rate_hz))
        dt = 1.0 / case.sample_rate_hz
        alpha = dt / (p["time_constant_s"] + dt)  # first-order lag coefficient
        y = 0.0
        out: list[float] = []
        for i in range(n):
            t = i * dt
            if case.stimulus == "step":
                x = case.amplitude
            elif case.stimulus == "sine":
                x = case.amplitude * math.sin(2 * math.pi * case.frequency_hz * t)
            elif case.stimulus == "ramp":
                x = case.amplitude * min(1.0, t / max(case.duration_s, dt))
            elif case.stimulus == "dc":
                x = case.amplitude
            else:
                raise ValueError(f"unknown stimulus: {case.stimulus}")
            target = p["gain"] * x + p["offset"] + p["thermal_drift_per_s"] * t
            y += alpha * (target - y)
            sample = max(-p["saturation"], min(p["saturation"], y))
            sample += rng.gauss(0.0, p["noise_std"])
            if abs(sample) > MAX_OUTPUT:
                raise SafetyTrip(f"over-current interlock: output {sample:.2f} exceeded {MAX_OUTPUT}")
            out.append(sample)
        return out
