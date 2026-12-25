"""Measure the numbers quoted in docs/BENCHMARKS.md. Stdlib only.

    python scripts/benchmark.py
"""
from __future__ import annotations

import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hil_runner.core.analytics import repeatability_study
from hil_runner.core.deployment import DeploymentManager
from hil_runner.core.loader import load_firmware, load_suite
from hil_runner.core.mongo_store import MemoryStore
from hil_runner.core.runner import Runner
from hil_runner.hardware.simulator import SimulatedDAQ


def timed(label: str, fn, reps: int = 20) -> None:
    samples = []
    for _ in range(reps):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000)
    print(f"{label:<46} median {statistics.median(samples):7.1f} ms   "
          f"p95 {sorted(samples)[int(reps * 0.95) - 1]:7.1f} ms")


def main() -> None:
    suite = load_suite(ROOT / "examples/suites/motor_controller.json")
    good = load_firmware(ROOT / "examples/firmware/v1.0.0.json")
    bad = load_firmware(ROOT / "examples/firmware/v1.1.0-regressed.json")

    def full_suite() -> None:
        dut = SimulatedDAQ()
        dut.load_firmware(good)
        Runner(dut).run_suite(suite)

    def deploy_and_rollback() -> None:
        mgr = DeploymentManager(SimulatedDAQ(), MemoryStore())
        mgr.establish_baseline(good, suite)
        mgr.deploy(bad, suite)

    def cpk_study() -> None:
        dut = SimulatedDAQ()
        dut.load_firmware(good)
        repeatability_study(Runner(dut), suite, repetitions=30)

    timed("Full 6-case HIL suite", full_suite)
    timed("Baseline + regressed deploy + rollback + verify", deploy_and_rollback)
    timed("30-unit Cpk repeatability study", cpk_study, reps=5)


if __name__ == "__main__":
    main()
