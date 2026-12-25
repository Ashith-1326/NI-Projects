"""Real-world paths: protocol drivers over real sockets, flasher hook,
API-key auth, webhook alerts, scheduler, station config.

The SCPI/Modbus drivers are tested against simulated instruments that
implement the actual wire protocols on threaded TCP servers — framing,
error queues, exception responses and the full deploy/rollback loop all
run over real sockets, exactly as they would against bench hardware.
"""
import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from hil_runner.core.alerts import WebhookNotifier
from hil_runner.core.deployment import DeploymentManager
from hil_runner.core.flasher import Flasher, FlashError
from hil_runner.core.loader import load_firmware, load_suite
from hil_runner.core.models import FirmwareBundle
from hil_runner.core.mongo_store import MemoryStore
from hil_runner.core.scheduler import ScheduledRunner
from hil_runner.hardware.modbus import ModbusDevice, ModbusException
from hil_runner.hardware.scpi import SCPIDevice, SCPIError
from hil_runner.hardware.sim_instrument import SimulatedModbusDevice, SimulatedSCPIInstrument
from hil_runner.hardware.simulator import SimulatedDAQ
from hil_runner.station import build_dut, load_station_config, station_status

ROOT = Path(__file__).resolve().parent.parent
SUITE = load_suite(ROOT / "examples/suites/motor_controller.json")


def fw(name):
    return load_firmware(ROOT / "examples/firmware" / name)


@pytest.fixture()
def scpi_server():
    server = SimulatedSCPIInstrument(port=0).start()
    yield server
    server.stop()


@pytest.fixture()
def modbus_server():
    server = SimulatedModbusDevice(port=0).start()
    yield server
    server.stop()


# --- SCPI driver over real TCP ------------------------------------------------
def test_scpi_identify_set_measure_and_error_queue(scpi_server):
    dev = SCPIDevice(port=scpi_server.port, timeout_s=3)
    assert "SCPI-DUT-1000" in dev.identify()
    dev.load_firmware(fw("v1.0.0.json"))
    dev.command(":DUT:SEED 7")
    dev.command(":DUT:SAMPle:PERiod 0.001")
    for _ in range(300):  # settle toward 2 V
        dev.set_stimulus_voltage(2.0)
        value = dev.measure_voltage()
    assert value == pytest.approx(2.0, abs=0.05)
    dev.check_errors()  # clean queue: no raise
    dev.command("BOGUS:HEADER 1")
    with pytest.raises(SCPIError, match="Undefined header"):
        dev.check_errors()
    health = dev.health()
    assert health["connection"] == "connected" and health["simulated"] is False
    dev.close()


def test_scpi_full_deploy_rollback_promote_over_tcp(scpi_server):
    dev = SCPIDevice(port=scpi_server.port, timeout_s=3)
    mgr = DeploymentManager(dev, MemoryStore())
    mgr.establish_baseline(fw("v1.0.0.json"), SUITE)
    assert mgr.deploy(fw("v1.1.0-regressed.json"), SUITE).action == "rolled_back"
    assert mgr.deploy(fw("v1.1.1.json"), SUITE).action == "promoted"
    assert dev.current_version() == "v1.1.1"
    dev.close()


def test_scpi_reconnects_after_socket_drop(scpi_server):
    dev = SCPIDevice(port=scpi_server.port, timeout_s=3)
    dev.identify()
    dev._sock.close()  # simulate a dropped cable / instrument reboot
    dev._sock = None
    assert "SCPI-DUT" in dev.identify()  # transparent reconnect
    dev.close()


def test_scpi_down_instrument_reports_honestly():
    dev = SCPIDevice(host="127.0.0.1", port=1, timeout_s=0.5)
    health = dev.health()
    assert health["connection"] == "down"
    assert health["last_error"]


# --- Modbus driver over real TCP ------------------------------------------------
def test_modbus_read_write_and_exception(modbus_server):
    dev = ModbusDevice(port=modbus_server.port, timeout_s=3)
    assert "0x4849" in dev.identify()
    dev.write_register(20, 1234)
    assert dev.read_registers(20)[0] == 1234
    dev.write_registers(21, [10, 20, 30])
    assert dev.read_registers(21, 3) == [10, 20, 30]
    with pytest.raises(ModbusException) as excinfo:
        dev.read_registers(9999)  # illegal data address
    assert excinfo.value.code == 2
    dev.close()


def test_modbus_full_deploy_rollback_promote_over_tcp(modbus_server):
    dev = ModbusDevice(port=modbus_server.port, timeout_s=3)
    mgr = DeploymentManager(dev, MemoryStore())
    mgr.establish_baseline(fw("v1.0.0.json"), SUITE)
    assert mgr.deploy(fw("v1.1.0-regressed.json"), SUITE).action == "rolled_back"
    assert mgr.deploy(fw("v1.1.1.json"), SUITE).action == "promoted"
    health = dev.health()
    assert health["connection"] == "connected" and health["temperature_c"] == 41.0
    dev.close()


# --- station config ---------------------------------------------------------------
def test_station_config_env_and_file(tmp_path):
    cfg_file = tmp_path / "station.json"
    cfg_file.write_text(json.dumps(
        {"backend": "scpi", "scpi": {"host": "10.0.0.9", "port": 5025}}))
    config = load_station_config(cfg_file, env={})
    assert config["backend"] == "scpi" and config["scpi"]["host"] == "10.0.0.9"
    overridden = load_station_config(
        cfg_file, env={"HIL_BACKEND": "modbus", "HIL_MODBUS_HOST": "10.0.0.10",
                       "HIL_FLASH_CMD": "flash {file}", "HIL_SCHEDULE_MINUTES": "30"})
    assert overridden["backend"] == "modbus"
    assert overridden["modbus"]["host"] == "10.0.0.10"
    assert overridden["flasher"]["command"] == "flash {file}"
    assert overridden["schedule_minutes"] == 30.0
    with pytest.raises(ValueError, match="unknown backend"):
        load_station_config(env={"HIL_BACKEND": "carrier-pigeon"})
    status = station_status(load_station_config(env={}), SimulatedDAQ())
    assert status["simulated"] is True and status["connection"] == "simulated"
    assert isinstance(build_dut(load_station_config(env={})), SimulatedDAQ)


def test_station_examples_are_valid():
    for name in ("simulator", "scpi-bench", "modbus-plc", "ni-daqmx"):
        config = load_station_config(ROOT / f"examples/station/{name}.json", env={})
        assert config["backend"] in ("simulator", "scpi", "modbus", "ni-daqmx")


# --- external flasher hook ---------------------------------------------------------
def _stub_flasher(tmp_path, exit_code, log_name="flash.log"):
    script = tmp_path / "stub_flash.py"
    script.write_text(
        "import pathlib, sys\n"
        f"pathlib.Path({str(tmp_path / log_name)!r}).write_text(' '.join(sys.argv[1:]))\n"
        "print('stub flasher output')\n"
        f"sys.exit({exit_code})\n")
    return f"{sys.executable} {script} --file {{file}} --version {{version}}"


def test_flasher_success_and_failure(tmp_path):
    bundle = FirmwareBundle("v1.0.0", {"gain": 1.0}).seal()
    result = Flasher(_stub_flasher(tmp_path, 0)).flash(bundle)
    assert result.returncode == 0 and "stub flasher" in result.output
    assert "v1.0.0" in (tmp_path / "flash.log").read_text()
    with pytest.raises(FlashError, match="exited 3"):
        Flasher(_stub_flasher(tmp_path, 3)).flash(bundle)
    with pytest.raises(FlashError, match="could not start"):
        Flasher("/nonexistent/flash-tool {file}").flash(bundle)


def test_flash_failure_blocks_promotion_and_rolls_back(tmp_path):
    # Candidate flash fails (stub fails only for v1.1.1), baseline/rollback ok.
    script = tmp_path / "selective_flash.py"
    script.write_text(
        "import sys\n"
        "sys.exit(1 if 'v1.1.1' in ' '.join(sys.argv) else 0)\n")
    mgr = DeploymentManager(
        SimulatedDAQ(), MemoryStore(),
        flasher=Flasher(f"{sys.executable} {script} {{version}}"))
    mgr.establish_baseline(fw("v1.0.0.json"), SUITE)
    outcome = mgr.deploy(fw("v1.1.1.json"), SUITE)
    assert outcome.action == "rolled_back"
    assert outcome.active_version == "v1.0.0"
    assert outcome.verification_run is not None and not outcome.verification_run.failed
    events = [row["event"] for row in mgr.store.audit_log(20)]
    assert "flash:failed" in events and "flash:ok" in events


# --- webhook alerts ------------------------------------------------------------------
def test_webhook_payload_and_failure_audit():
    received = []

    class Sink(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(
                int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Sink)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        notifier = WebhookNotifier(f"http://127.0.0.1:{server.server_port}/hook")
        assert notifier.notify("auto_rollback", "rolled back", wait=True,
                               firmware="v1.1.0") is True
        assert received[0]["text"] == "rolled back"
        assert received[0]["event"] == "auto_rollback"
        assert received[0]["firmware"] == "v1.1.0"
    finally:
        server.shutdown()
    audits = []
    dead = WebhookNotifier("http://127.0.0.1:1/hook", timeout_s=0.5,
                           audit=lambda e, d: audits.append(e))
    assert dead.notify("promoted", "x", wait=True) is False  # never fatal
    assert audits == ["webhook:failed"]


def test_manager_sends_webhook_on_rollback():
    sent = []

    class FakeNotifier:
        def notify(self, event, text, **fields):
            sent.append((event, text))

    mgr = DeploymentManager(SimulatedDAQ(), MemoryStore(), notifier=FakeNotifier())
    mgr.establish_baseline(fw("v1.0.0.json"), SUITE)
    mgr.deploy(fw("v1.1.0-regressed.json"), SUITE)
    mgr.deploy(fw("v1.1.1.json"), SUITE)
    assert [e for e, _ in sent] == ["baseline_established", "auto_rollback", "promoted"]


# --- scheduled runs ---------------------------------------------------------------------
def test_scheduled_runner_records_and_alerts():
    sent = []

    class FakeNotifier:
        def notify(self, event, text, **fields):
            sent.append(event)

    mgr = DeploymentManager(SimulatedDAQ(), MemoryStore())
    mgr.establish_baseline(fw("v1.0.0.json"), SUITE)
    scheduler = ScheduledRunner(mgr, lambda: SUITE, interval_s=60,
                                notifier=FakeNotifier())
    ok = scheduler.run_once()
    assert ok["regressed"] is False and sent == []
    # Station drifts between deploys: regressed params under the same version.
    mgr.dut.load_firmware(fw("v1.1.0-regressed.json"))
    bad = scheduler.run_once()
    assert bad["regressed"] is True and sent == ["scheduled_regression"]
    events = [row["event"] for row in mgr.store.audit_log(20)]
    assert "scheduled:run" in events and "scheduled:regression" in events


# --- API key auth + station health ---------------------------------------------------------
def test_api_key_required_for_mutations(monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    monkeypatch.setenv("HIL_API_KEY", "station-secret")
    # Fresh import so the module reads the env at startup, like production.
    for name in list(sys.modules):
        if name == "hil_runner.api":
            del sys.modules[name]
    try:
        from fastapi.testclient import TestClient

        from hil_runner.api import app
        client = TestClient(app)
        health = client.get("/api/health").json()  # reads stay open
        assert health["station"]["auth_required"] is True
        assert health["station"]["backend"] == "simulator"
        assert health["station"]["simulated"] is True
        assert client.post("/api/demo").status_code == 401
        assert client.post("/api/demo",
                           headers={"X-API-Key": "wrong"}).status_code == 401
        ok = client.post("/api/demo", headers={"X-API-Key": "station-secret"})
        assert ok.status_code == 200
        assert [s["action"] for s in ok.json()["steps"]] == [
            "baseline_established", "rolled_back", "promoted"]
    finally:
        monkeypatch.delenv("HIL_API_KEY", raising=False)
        sys.modules.pop("hil_runner.api", None)


def test_sim_instrument_cli_serves_real_protocol():
    proc = subprocess.Popen(
        [sys.executable, "-m", "hil_runner.cli", "sim-instrument",
         "--protocol", "scpi", "--host", "127.0.0.1", "--port", "0"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, cwd=ROOT)
    try:
        line = proc.stdout.readline()
        assert "listening" in line
        port = int(line.rsplit(":", 1)[1].split()[0])
        dev = SCPIDevice(port=port, timeout_s=3)
        assert "SCPI-DUT" in dev.identify()
        dev.close()
    finally:
        proc.terminate()
        proc.wait(timeout=10)
