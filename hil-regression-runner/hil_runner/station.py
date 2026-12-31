"""Station configuration: which backend, which instrument, which hooks.

A station PC is configured once, in ``station.json`` (see
``examples/station/``) or purely through environment variables. Resolution
order: explicit path argument > ``HIL_STATION_CONFIG`` > ``./station.json``
> built-in simulator defaults. Environment variables always override the
file, so a container/CI job can retarget a station without editing JSON.

Example station.json (SCPI bench instrument):

    {
      "station_name": "Bench 3",
      "backend": "scpi",
      "scpi": {"host": "192.168.1.50", "port": 5025},
      "flasher": {"command": "openocd -f board/stm32f4discovery.cfg "
                             "-c \\"program {file} verify reset exit\\"",
                  "timeout_s": 120},
      "webhook_url": "https://hooks.slack.com/services/...",
      "schedule_minutes": 60
    }
"""
from __future__ import annotations

import json
import os
from pathlib import Path

BACKENDS = ("simulator", "ni-daqmx", "scpi", "modbus")

_DEFAULTS: dict = {
    "station_name": "HIL station",
    "backend": "simulator",
    "scpi": {"host": "127.0.0.1", "port": 5025, "timeout_s": 5.0,
             "send_params": True, "max_voltage": 10.0, "name": ""},
    "modbus": {"host": "127.0.0.1", "port": 502, "unit_id": 1, "timeout_s": 5.0,
               "send_params": True, "max_voltage": 10.0, "name": "",
               "registers": {}, "scaling": {}},
    "ni_daqmx": {"ao_channel": "Dev1/ao0", "ai_channel": "Dev1/ai0"},
    "flasher": {"command": "", "timeout_s": 120.0},
    "webhook_url": "",
    "schedule_minutes": 0.0,
}


def _merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_station_config(path: str | Path | None = None,
                        env: dict | None = None) -> dict:
    """Load station.json (if any) and apply environment overrides."""
    env = os.environ if env is None else env
    config = json.loads(json.dumps(_DEFAULTS))  # deep copy
    candidate = path or env.get("HIL_STATION_CONFIG")
    if candidate:
        config = _merge(config, json.loads(Path(candidate).read_text()))
    elif Path("station.json").exists():
        config = _merge(config, json.loads(Path("station.json").read_text()))

    # Environment overrides (deployment-friendly, no file editing).
    if env.get("HIL_STATION_NAME"):
        config["station_name"] = env["HIL_STATION_NAME"]
    if env.get("HIL_BACKEND"):
        config["backend"] = env["HIL_BACKEND"]
    if env.get("HIL_SCPI_HOST"):
        config["scpi"]["host"] = env["HIL_SCPI_HOST"]
    if env.get("HIL_SCPI_PORT"):
        config["scpi"]["port"] = int(env["HIL_SCPI_PORT"])
    if env.get("HIL_MODBUS_HOST"):
        config["modbus"]["host"] = env["HIL_MODBUS_HOST"]
    if env.get("HIL_MODBUS_PORT"):
        config["modbus"]["port"] = int(env["HIL_MODBUS_PORT"])
    if env.get("HIL_MODBUS_UNIT"):
        config["modbus"]["unit_id"] = int(env["HIL_MODBUS_UNIT"])
    if env.get("HIL_FLASH_CMD"):
        config["flasher"]["command"] = env["HIL_FLASH_CMD"]
    if env.get("HIL_FLASH_TIMEOUT_S"):
        config["flasher"]["timeout_s"] = float(env["HIL_FLASH_TIMEOUT_S"])
    if env.get("HIL_WEBHOOK_URL"):
        config["webhook_url"] = env["HIL_WEBHOOK_URL"]
    if env.get("HIL_SCHEDULE_MINUTES"):
        config["schedule_minutes"] = float(env["HIL_SCHEDULE_MINUTES"])

    backend = str(config["backend"]).lower().replace("_", "-")
    if backend == "sim":
        backend = "simulator"
    if backend not in BACKENDS:
        raise ValueError(f"unknown backend {config['backend']!r}; choose from {BACKENDS}")
    config["backend"] = backend
    return config


def build_dut(config: dict):
    """Construct the DUT backend selected by the station config."""
    backend = config["backend"]
    if backend == "simulator":
        from .hardware.simulator import SimulatedDAQ
        return SimulatedDAQ()
    if backend == "ni-daqmx":
        from .hardware.ni_daqmx import NIDAQmxDevice
        return NIDAQmxDevice(**config["ni_daqmx"])
    if backend == "scpi":
        from .hardware.scpi import SCPIDevice
        return SCPIDevice(**config["scpi"])
    if backend == "modbus":
        from .hardware.modbus import ModbusDevice
        return ModbusDevice(**config["modbus"])
    raise ValueError(f"unknown backend {backend!r}")  # pragma: no cover


def build_flasher(config: dict):
    """External flasher hook, or None when not configured (simulated deploy)."""
    command = (config.get("flasher") or {}).get("command", "").strip()
    if not command:
        return None
    from .core.flasher import Flasher
    return Flasher(command, timeout_s=float(config["flasher"].get("timeout_s", 120.0)))


def build_notifier(config: dict, audit=None):
    """Webhook notifier, or None when no URL is configured."""
    url = (config.get("webhook_url") or "").strip()
    if not url:
        return None
    from .core.alerts import WebhookNotifier
    return WebhookNotifier(url, audit=audit)


def station_status(config: dict, dut, *, auth_required: bool = False) -> dict:
    """Honest station summary for /api/health and the dashboard panel."""
    try:
        health = dut.health()
    except Exception as exc:  # noqa: BLE001 - health must never take the API down
        health = {"backend": config["backend"], "connection": "down",
                  "last_error": str(exc)}
    simulated = config["backend"] == "simulator"
    return {
        "name": config.get("station_name", "HIL station"),
        "backend": config["backend"],
        "connection": health.get("connection", "simulated" if simulated else "unknown"),
        "simulated": simulated,
        "identity": health.get("identity") or (
            "Simulated DUT (physics model, no hardware attached)" if simulated
            else health.get("backend", config["backend"])),
        # Instrument host/port are deliberately not exposed: this status is
        # served on the public health endpoint.
        "last_error": health.get("last_error"),
        "flasher_configured": bool((config.get("flasher") or {}).get("command")),
        "webhook_configured": bool(config.get("webhook_url")),
        "schedule_minutes": float(config.get("schedule_minutes") or 0),
        "auth_required": auth_required,
    }
