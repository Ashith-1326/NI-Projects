"""Builds registry, seeded station history and gate statistics."""
from pathlib import Path

import pytest

from hil_runner.core.loader import load_suite
from hil_runner.core.mongo_store import MemoryStore
from hil_runner.hardware.simulator import SimulatedDAQ
from hil_runner.registry import compute_stats, seed_station_history

ROOT = Path(__file__).resolve().parent.parent
SUITES = {
    "motor_controller": ROOT / "examples/suites/motor_controller.json",
    "power_supply": ROOT / "examples/suites/power_supply.json",
    "sensor_frontend": ROOT / "examples/suites/sensor_frontend.json",
}
GOOD = {"gain": 1.002, "offset": 0.001, "time_constant_s": 0.048,
        "noise_std": 0.0018, "saturation": 10.0, "temperature_c": 41.0}
REGRESSED = {"gain": 1.18, "offset": 0.08, "time_constant_s": 0.09,
             "noise_std": 0.01, "saturation": 10.0, "temperature_c": 55.0}


def _suites():
    return {k: load_suite(v) for k, v in SUITES.items()}


def test_seed_populates_operational_history_and_is_idempotent():
    store, dut = MemoryStore(), SimulatedDAQ()
    assert seed_station_history(store, dut, _suites()) is True
    builds = {b["version"]: b for b in store.list_builds()}
    assert builds["v2.4.0"]["status"] == "active"
    assert builds["v2.4.0-rc1"]["status"] == "rolled-back"
    assert builds["v2.4.1"]["status"] == "candidate"
    assert builds["v2.3.0"]["status"] == "superseded"
    assert dut.current_version() == "v2.4.0"
    assert len(store.history(50)) >= 10
    assert store.get_baseline("motor_controller_regression")[0] == "v2.3.0"
    deployments = store.deployments(50)
    assert [d["action"] for d in deployments].count("auto_rollback") == 1
    assert all(d["triggered_by"] for d in deployments)
    # Second boot over existing data must not duplicate or overwrite.
    assert seed_station_history(store, dut, _suites()) is False
    assert len(store.list_builds()) == 6


def test_seed_disabled_by_env(monkeypatch):
    monkeypatch.setenv("HIL_SEED", "0")
    store, dut = MemoryStore(), SimulatedDAQ()
    assert seed_station_history(store, dut, _suites()) is False
    assert store.list_builds() == [] and store.history() == []


def test_stats_from_seeded_history():
    store, dut = MemoryStore(), SimulatedDAQ()
    seed_station_history(store, dut, _suites())
    stats = compute_stats(store, active_version="v2.4.0", last_known_good="v2.4.0")
    assert stats["rollbacks_prevented"] == 1
    assert stats["promotions"] == 3
    assert stats["builds_total"] == 6
    assert stats["case_pass_rate"] > 85
    assert len(stats["pass_rate_series"]) == 14
    assert stats["active_build_age_s"] > 86400


def test_builds_registry_api_register_deploy_rollback_promote():
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from hil_runner.api import app
    client = TestClient(app)

    bad = client.post("/api/builds", json={
        "version": "v9.0.0-rc1", "commit_sha": "abc123def456",
        "branch": "feature/x", "author": "test", "params": REGRESSED})
    assert bad.status_code == 201, bad.text
    assert bad.json()["status"] == "candidate"
    assert len(bad.json()["artifact_sha256"]) == 64
    dup = client.post("/api/builds", json={"version": "v9.0.0-rc1", "params": GOOD})
    assert dup.status_code == 409

    outcome = client.post("/api/builds/v9.0.0-rc1/deploy",
                          json={"triggered_by": "ci"}).json()
    assert outcome["action"] == "rolled_back"
    assert client.get("/api/builds/v9.0.0-rc1").json()["status"] == "rolled-back"
    assert client.get("/api/builds/nope").status_code == 404
    assert client.post("/api/builds/nope/deploy", json={}).status_code == 404

    good = client.post("/api/builds", json={
        "version": "v9.0.1", "commit_sha": "def456abc123", "branch": "release/9.0",
        "author": "test", "params": GOOD})
    assert good.status_code == 201
    outcome = client.post("/api/builds/v9.0.1/deploy", json={}).json()
    assert outcome["action"] == "promoted"
    assert client.get("/api/builds/v9.0.1").json()["status"] == "active"

    rerun = client.post("/api/gate/rerun", json={}).json()
    assert rerun["action"] == "gate_rerun" and rerun["run"]["failed"] == 0

    stats = client.get("/api/stats").json()
    assert stats["active_version"] == "v9.0.1"
    assert stats["rollbacks_prevented"] >= 1
    station = client.get("/api/station").json()
    assert station["station"]["backend"] == "simulator"
    assert "gate_policy" in station
