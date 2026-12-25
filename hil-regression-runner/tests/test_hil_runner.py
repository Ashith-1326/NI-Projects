"""End-to-end and unit tests. Run: python -m pytest"""
from pathlib import Path

import pytest

from hil_runner.core.deployment import DeploymentManager
from hil_runner.core.loader import load_firmware, load_suite
from hil_runner.core.metrics import compute_metrics
from hil_runner.core.models import FirmwareBundle, Severity
from hil_runner.core.regression import evaluate
from hil_runner.core.report import html_report, junit_xml
from hil_runner.core.runner import Runner
from hil_runner.core.store import Store
from hil_runner.hardware.simulator import SimulatedDAQ

ROOT = Path(__file__).resolve().parent.parent
SUITE = ROOT / "examples/suites/motor_controller.json"


def bundle(version, **params):
    base = {"gain": 1.0, "offset": 0.001, "time_constant_s": 0.05,
            "noise_std": 0.002, "saturation": 10.0, "temperature_c": 42.0}
    return FirmwareBundle(version, {**base, **params}).seal()


def manager(tmp_path):
    return DeploymentManager(SimulatedDAQ(), Store(tmp_path / "t.db"), tmp_path / "state.json")


# --- metrics ---------------------------------------------------------------
def test_metrics_on_known_signal():
    m = compute_metrics([2.0] * 1000, 1000, target=2.0)
    assert m["steady_state"] == pytest.approx(2.0)
    assert m["std"] == pytest.approx(0.0, abs=1e-9)
    assert m["steady_state_error_pct"] == pytest.approx(0.0)


# --- simulator / safety ----------------------------------------------------
def test_checksum_tampering_refused():
    dut = SimulatedDAQ()
    bad = bundle("v9")
    bad.params["gain"] = 2.0  # tamper after sealing
    with pytest.raises(ValueError, match="checksum"):
        dut.load_firmware(bad)


def test_over_temperature_interlock(tmp_path):
    suite = load_suite(SUITE)
    dut = SimulatedDAQ()
    dut.load_firmware(bundle("hot", temperature_c=120.0))
    run = Runner(dut).run_suite(suite)
    assert run.status.value == "ABORTED_SAFETY"
    assert run.has_critical


def test_deterministic_captures():
    suite = load_suite(SUITE)
    dut = SimulatedDAQ()
    dut.load_firmware(bundle("v1"))
    a = dut.run_stimulus(suite.cases[0], seed=123)
    b = dut.run_stimulus(suite.cases[0], seed=123)
    assert a == b


# --- regression detection --------------------------------------------------
def test_baseline_drift_caught_even_when_in_spec():
    suite = load_suite(SUITE)
    case = suite.cases[0]  # steady_state 1.9..2.1, max 3% drift
    severity, failures, _ = evaluate(case, {"steady_state": 2.09, "settling_time_s": 0.2,
                                            "overshoot_pct": 0.0},
                                     {"steady_state": 2.0, "settling_time_s": 0.2})
    assert severity is Severity.CRITICAL
    assert any("regressed" in f for f in failures)


# --- the headline flow: deploy -> regress -> auto-rollback -> promote ------
def test_auto_rollback_on_regressed_firmware(tmp_path):
    mgr = manager(tmp_path)
    suite = load_suite(SUITE)
    mgr.establish_baseline(load_firmware(ROOT / "examples/firmware/v1.0.0.json"), suite)

    outcome = mgr.deploy(load_firmware(ROOT / "examples/firmware/v1.1.0-regressed.json"), suite)
    assert outcome.action == "rolled_back"
    assert outcome.active_version == "v1.0.0"
    assert outcome.run.has_critical
    assert outcome.verification_run is not None and not outcome.verification_run.failed
    assert mgr.dut.current_version() == "v1.0.0"
    assert mgr.last_known_good().version == "v1.0.0"


def test_good_firmware_is_promoted(tmp_path):
    mgr = manager(tmp_path)
    suite = load_suite(SUITE)
    mgr.establish_baseline(load_firmware(ROOT / "examples/firmware/v1.0.0.json"), suite)
    outcome = mgr.deploy(load_firmware(ROOT / "examples/firmware/v1.1.1.json"), suite)
    assert outcome.action == "promoted"
    assert mgr.last_known_good().version == "v1.1.1"


def test_failing_build_cannot_become_baseline(tmp_path):
    mgr = manager(tmp_path)
    with pytest.raises(RuntimeError, match="refusing to bless"):
        mgr.establish_baseline(
            load_firmware(ROOT / "examples/firmware/v1.1.0-regressed.json"), load_suite(SUITE))


def test_deploy_without_baseline_rejected(tmp_path):
    mgr = manager(tmp_path)
    with pytest.raises(RuntimeError, match="no golden baseline"):
        mgr.deploy(bundle("v1"), load_suite(SUITE))


# --- reporting / persistence ----------------------------------------------
def test_reports_and_history(tmp_path):
    mgr = manager(tmp_path)
    suite = load_suite(SUITE)
    run = mgr.establish_baseline(bundle("v1.0.0"), suite)
    assert "Regression Report" in html_report(run)
    assert "<testsuite" in junit_xml(run)
    assert mgr.store.history()[0]["firmware_version"] == "v1.0.0"
    assert mgr.store.audit_log()


# --- full-stack: Mongo/memory store interface + API ------------------------
def test_memory_store_full_rollback_flow():
    from hil_runner.core.mongo_store import MemoryStore
    mgr = DeploymentManager(SimulatedDAQ(), MemoryStore())  # no state file: serverless mode
    suite = load_suite(SUITE)
    mgr.establish_baseline(load_firmware(ROOT / "examples/firmware/v1.0.0.json"), suite)
    outcome = mgr.deploy(load_firmware(ROOT / "examples/firmware/v1.1.0-regressed.json"), suite)
    assert outcome.action == "rolled_back"
    assert mgr.last_known_good().version == "v1.0.0"
    assert mgr.store.backend == "memory"
    assert len(mgr.store.history()) == 3  # baseline + failed deploy + verification
    mgr.store.reset()
    assert mgr.store.history() == [] and mgr.last_known_good() is None


def test_mongo_store_interface_matches():
    # The Mongo store must expose the same interface the manager depends on,
    # without needing a live Atlas cluster in CI.
    from hil_runner.core.mongo_store import MemoryStore, MongoStore
    for method in ("save_run", "history", "get_run", "save_baseline", "get_baseline",
                   "record_deployment", "deployments", "audit", "audit_log",
                   "get_kv", "set_kv", "reset", "save_build", "get_build", "list_builds"):
        assert callable(getattr(MongoStore, method)), method
        assert callable(getattr(MemoryStore, method)), method


def test_api_demo_endpoint():
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from hil_runner.api import app
    client = TestClient(app)
    assert client.get("/api/health").json()["status"] == "ok"
    demo = client.post("/api/demo").json()
    actions = [s["action"] for s in demo["steps"]]
    assert actions == ["baseline_established", "rolled_back", "promoted"]
    assert demo["state"]["last_known_good"] == "v1.1.1"
    custom = client.post("/api/deploy", json={
        "version": "v9.9.9", "params": {"gain": 1.25, "offset": 0.05,
        "time_constant_s": 0.09, "noise_std": 0.01, "saturation": 10.0,
        "temperature_c": 42.0}}).json()
    assert custom["action"] == "rolled_back"


# --- quality analytics: Cpk + SPC trends -----------------------------------
def test_cpk_math_and_verdicts():
    from hil_runner.core.analytics import capability_verdict, cpk
    assert cpk(mean=10.0, sigma=0.1, lsl=9.0, usl=11.0) == pytest.approx(10/3, rel=1e-6)
    assert cpk(mean=10.9, sigma=0.1, lsl=9.0, usl=11.0) == pytest.approx(1/3, rel=1e-6)
    assert cpk(mean=10.0, sigma=0.0, lsl=9.0, usl=11.0) is None
    assert capability_verdict(1.8) == "EXCELLENT"
    assert capability_verdict(1.4) == "CAPABLE"
    assert capability_verdict(0.9) == "NOT_CAPABLE"


def test_repeatability_study_is_capable_and_restores_dut():
    from hil_runner.core.analytics import repeatability_study
    dut = SimulatedDAQ()
    dut.load_firmware(bundle("v1.0.0"))
    before = dict(dut._params)
    study = repeatability_study(Runner(dut), load_suite(SUITE), repetitions=20)
    assert study["worst_cpk"] > 1.33
    assert study["overall_verdict"] in ("CAPABLE", "EXCELLENT")
    assert dut._params == before  # population perturbation must not leak


def test_trend_series_flags_regressed_run(tmp_path):
    from hil_runner.core.analytics import trend_series
    mgr = manager(tmp_path)
    suite = load_suite(SUITE)
    mgr.establish_baseline(load_firmware(ROOT / "examples/firmware/v1.0.0.json"), suite)
    mgr.deploy(load_firmware(ROOT / "examples/firmware/v1.1.0-regressed.json"), suite)
    trend = trend_series(mgr.store.all_runs(), "step_response_2v", "steady_state", 2.0)
    values = [p["value"] for p in trend["points"]]
    assert max(values) > 2.3 and min(values) < 2.05
    assert any(p["drift_pct"] > 3 for p in trend["points"])


def test_all_suites_catch_regressed_firmware(tmp_path):
    for suite_file in ("motor_controller.json", "power_supply.json", "sensor_frontend.json"):
        mgr = DeploymentManager(SimulatedDAQ(), Store(tmp_path / f"{suite_file}.db"),
                                tmp_path / f"{suite_file}.json")
        suite = load_suite(ROOT / "examples/suites" / suite_file)
        mgr.establish_baseline(load_firmware(ROOT / "examples/firmware/v1.0.0.json"), suite)
        bad = mgr.deploy(load_firmware(ROOT / "examples/firmware/v1.1.0-regressed.json"), suite)
        good = mgr.deploy(load_firmware(ROOT / "examples/firmware/v1.1.1.json"), suite)
        assert bad.action == "rolled_back", suite_file
        assert good.action == "promoted", suite_file


def test_signed_bundles_and_forgery_rejection(tmp_path):
    from hil_runner.core.mongo_store import MemoryStore
    key = "test-signing-key"
    mgr = DeploymentManager(SimulatedDAQ(), MemoryStore(), signing_key=key)
    suite = load_suite(SUITE)
    good = load_firmware(ROOT / "examples/firmware/v1.0.0.json").sign(key)
    mgr.establish_baseline(good, suite)
    forged = load_firmware(ROOT / "examples/firmware/v1.1.1.json").sign("attacker-key")
    with pytest.raises(ValueError, match="HMAC signature"):
        mgr.deploy(forged, suite)
    unsigned = load_firmware(ROOT / "examples/firmware/v1.1.1.json")
    with pytest.raises(ValueError, match="HMAC signature"):
        mgr.deploy(unsigned, suite)
    legit = load_firmware(ROOT / "examples/firmware/v1.1.1.json").sign(key)
    assert mgr.deploy(legit, suite).action == "promoted"
