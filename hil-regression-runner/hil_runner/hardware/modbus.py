"""Modbus TCP driver for industrial controllers (Emerson / PLC world).

Implements the Modbus TCP wire protocol directly with stdlib sockets:
MBAP framing, function codes 03 (read holding), 04 (read input),
06 (write single register) and 16 (write multiple registers), plus
exception-response decoding. No third-party Modbus library is needed on
the station PC.

Register map (defaults; every address and scale is configurable in
station.json to match the PLC program):

    Holding registers (FC03 read / FC06+FC16 write)
      0   device identity word (read-only by convention)
      1   stimulus, signed, millivolts (scale 1000)
      2-3 deterministic seed, 32-bit (writing resets the DUT state)
      4   sample period, microseconds
      10  gain x1000        11  offset mV (signed)   12  tau ms
      13  noise uV          14  saturation mV        15  temperature x10 C
    Input registers (FC04 read)
      0   measured output, signed, millivolts
      1   temperature x10 C
      2   status word

Writing the stimulus register advances the DUT one sample period; reading
the measurement register returns the resulting output — the same
set/measure cadence a PLC scan cycle provides.
"""
from __future__ import annotations

import math
import socket
import struct
import threading
from typing import Self

from ..core.models import FirmwareBundle, TestCase
from .base import SafetyTrip
from .simulator import DEFAULT_PARAMS, MAX_OUTPUT, MAX_TEMPERATURE_C

DEFAULT_PORT = 502

EXCEPTION_NAMES = {
    1: "illegal function",
    2: "illegal data address",
    3: "illegal data value",
    4: "slave device failure",
    6: "slave device busy",
}

DEFAULT_REGISTERS = {
    "identity": 0,
    "stimulus": 1,
    "seed": 2,          # 32-bit, occupies seed and seed+1
    "period_us": 4,
    "params_base": 10,  # gain, offset, tau, noise, saturation, temperature
    "measurement": 0,   # input register
    "temperature": 1,   # input register
    "status": 2,        # input register
}

DEFAULT_SCALING = {"stimulus": 1000.0, "measurement": 1000.0}  # volts -> counts


class ModbusException(Exception):
    """The device returned a Modbus exception response."""

    def __init__(self, code: int, function: int) -> None:
        self.code = code
        self.function = function
        super().__init__(
            f"Modbus exception {code} ({EXCEPTION_NAMES.get(code, 'unknown')}) "
            f"on function {function}")


def _to_signed(value: int) -> int:
    return value - 0x10000 if value & 0x8000 else value


def _to_unsigned(value: int) -> int:
    return value & 0xFFFF


class ModbusDevice:
    """DUT backend driving a Modbus TCP controller."""

    backend = "modbus"

    def __init__(self, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
                 unit_id: int = 1, timeout_s: float = 5.0,
                 registers: dict | None = None, scaling: dict | None = None,
                 send_params: bool = True, max_voltage: float = 10.0,
                 name: str = "") -> None:
        self.host = host
        self.port = int(port)
        self.unit_id = int(unit_id)
        self.timeout_s = float(timeout_s)
        self.registers = {**DEFAULT_REGISTERS, **(registers or {})}
        self.scaling = {**DEFAULT_SCALING, **(scaling or {})}
        self.send_params = send_params
        self.max_voltage = float(max_voltage)
        self.name = name
        self._sock: socket.socket | None = None
        self._tid = 0
        self._lock = threading.Lock()
        self._version = "unprovisioned"
        self._params = dict(DEFAULT_PARAMS)
        self._identity: str | None = None
        self._last_error: str | None = None

    # -- connection ------------------------------------------------------------
    def _connect_locked(self) -> None:
        if self._sock is not None:
            return
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout_s)
        sock.settimeout(self.timeout_s)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock = sock
        self._last_error = None

    def _close_locked(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def __enter__(self) -> Self:
        self.identify()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- wire protocol -----------------------------------------------------------
    def _recv_exact_locked(self, count: int) -> bytes:
        assert self._sock is not None
        data = b""
        while len(data) < count:
            chunk = self._sock.recv(count - len(data))
            if not chunk:
                raise ConnectionError("Modbus device closed the connection")
            data += chunk
        return data

    def _request_locked(self, pdu: bytes) -> bytes:
        """Send one MBAP-framed request, return the response PDU."""
        self._connect_locked()
        self._tid = (self._tid + 1) & 0xFFFF
        tid = self._tid
        frame = struct.pack(">HHHB", tid, 0, len(pdu) + 1, self.unit_id) + pdu
        assert self._sock is not None
        self._sock.sendall(frame)
        header = self._recv_exact_locked(7)
        r_tid, _proto, length, _unit = struct.unpack(">HHHB", header)
        body = self._recv_exact_locked(length - 1)
        if r_tid != tid:
            raise ConnectionError(f"Modbus transaction id mismatch: {r_tid} != {tid}")
        if body and body[0] & 0x80:  # exception response
            raise ModbusException(body[1] if len(body) > 1 else 0, body[0] & 0x7F)
        return body

    def _transact(self, pdu: bytes) -> bytes:
        with self._lock:
            for attempt in (1, 2):
                try:
                    return self._request_locked(pdu)
                except ModbusException:
                    raise  # device answered; reconnecting will not help
                except (OSError, ConnectionError) as exc:
                    self._last_error = str(exc)
                    self._close_locked()
                    if attempt == 2:
                        raise ConnectionError(
                            f"Modbus device at {self.host}:{self.port} "
                            f"unreachable: {exc}") from exc
            raise AssertionError("unreachable")  # pragma: no cover

    # -- register access -----------------------------------------------------------
    def read_registers(self, address: int, count: int = 1,
                       input_registers: bool = False) -> list[int]:
        function = 4 if input_registers else 3
        pdu = struct.pack(">BHH", function, address, count)
        body = self._transact(pdu)
        if len(body) < 2 or body[0] != function:
            raise ConnectionError(f"malformed Modbus read response: {body.hex()}")
        byte_count = body[1]
        values = struct.unpack(f">{byte_count // 2}H", body[2:2 + byte_count])
        return list(values)

    def write_register(self, address: int, value: int) -> None:
        pdu = struct.pack(">BHH", 6, address, _to_unsigned(value))
        body = self._transact(pdu)
        if body[:1] != b"\x06":
            raise ConnectionError(f"malformed Modbus write response: {body.hex()}")

    def write_registers(self, address: int, values: list[int]) -> None:
        payload = b"".join(struct.pack(">H", _to_unsigned(v)) for v in values)
        pdu = struct.pack(">BHHB", 16, address, len(values), len(payload)) + payload
        body = self._transact(pdu)
        if body[:1] != b"\x10":
            raise ConnectionError(f"malformed Modbus write-multiple response: {body.hex()}")

    # -- stimulus / measurement -----------------------------------------------------
    def set_stimulus_voltage(self, volts: float) -> None:
        if abs(volts) > self.max_voltage:
            raise SafetyTrip(
                f"stimulus {volts:.3f} V exceeds station limit {self.max_voltage} V")
        counts = round(volts * self.scaling["stimulus"])
        self.write_register(self.registers["stimulus"], counts)

    def measure_voltage(self) -> float:
        raw = self.read_registers(self.registers["measurement"], 1,
                                  input_registers=True)[0]
        return _to_signed(raw) / self.scaling["measurement"]

    def temperature_c(self) -> float | None:
        try:
            raw = self.read_registers(self.registers["temperature"], 1,
                                      input_registers=True)[0]
            return _to_signed(raw) / 10.0
        except (ConnectionError, ModbusException):
            return None

    def identify(self) -> str:
        raw = self.read_registers(self.registers["identity"], 1)[0]
        self._identity = (self.name or
                          f"Modbus device 0x{raw:04X} unit {self.unit_id} "
                          f"@ {self.host}:{self.port}")
        return self._identity

    # -- DUT interface ----------------------------------------------------------------
    def load_firmware(self, bundle: FirmwareBundle) -> None:
        if not bundle.verify():
            raise ValueError(f"checksum mismatch for firmware {bundle.version}; refusing to flash")
        self._params = {**DEFAULT_PARAMS, **bundle.params}
        if self.send_params:
            p = self._params
            self.write_registers(self.registers["params_base"], [
                round(p["gain"] * 1000),
                round(p["offset"] * 1000),
                round(p["time_constant_s"] * 1000),
                round(p["noise_std"] * 1_000_000),
                round(p["saturation"] * 1000),
                round(p["temperature_c"] * 10),
            ])
        self._version = bundle.version

    def current_version(self) -> str:
        return self._version

    def health(self) -> dict:
        status = "down"
        identity = self._identity
        temp = None
        try:
            identity = self.identify()
            temp = self.temperature_c()
            status = "connected"
        except (OSError, ConnectionError, ModbusException) as exc:
            self._last_error = str(exc)
            status = "down" if identity is None else "degraded"
        return {
            "backend": self.backend,
            "connection": status,
            "simulated": False,
            "identity": identity or self.name or
                        f"Modbus unit {self.unit_id} @ {self.host}:{self.port}",
            "host": self.host,
            "port": self.port,
            "unit_id": self.unit_id,
            "firmware": self._version,
            "temperature_c": temp,
            "last_error": self._last_error,
        }

    def run_stimulus(self, case: TestCase, seed: int) -> list[float]:
        if abs(case.amplitude) > self.max_voltage:
            raise SafetyTrip(
                f"case amplitude {case.amplitude} V exceeds station limit "
                f"{self.max_voltage} V")
        temp = self.temperature_c()
        if temp is not None and temp > MAX_TEMPERATURE_C:
            raise SafetyTrip(
                f"over-temperature interlock: {temp:.1f}C > {MAX_TEMPERATURE_C}C")
        n = max(1, int(case.duration_s * case.sample_rate_hz))
        dt = 1.0 / case.sample_rate_hz
        if self.send_params:
            self.write_register(self.registers["period_us"], round(dt * 1_000_000))
            seed_addr = self.registers["seed"]
            self.write_registers(seed_addr, [(seed >> 16) & 0xFFFF, seed & 0xFFFF])
        out: list[float] = []
        for i in range(n):
            t = i * dt
            if case.stimulus == "sine":
                x = case.amplitude * math.sin(2 * math.pi * case.frequency_hz * t)
            elif case.stimulus == "ramp":
                x = case.amplitude * min(1.0, t / max(case.duration_s, dt))
            elif case.stimulus in ("step", "dc"):
                x = case.amplitude
            else:
                raise ValueError(f"unknown stimulus: {case.stimulus}")
            self.set_stimulus_voltage(x)
            sample = self.measure_voltage()
            if abs(sample) > MAX_OUTPUT:
                raise SafetyTrip(
                    f"over-current interlock: output {sample:.2f} exceeded {MAX_OUTPUT}")
            out.append(sample)
        return out
