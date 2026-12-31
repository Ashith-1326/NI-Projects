"""SCPI-over-TCP driver for bench instruments (Keysight / Tektronix / Rigol).

Most modern bench supplies, SMUs, DMMs and oscilloscopes expose a raw SCPI
socket (conventionally TCP port 5025, the LXI raw-socket port). This driver
speaks that protocol directly with the stdlib ``socket`` module — no VISA
runtime required on the station PC.

Two command families are used:

* Standard SCPI for stimulus/measurement: ``*IDN?``, ``SOURce:VOLTage``,
  ``OUTPut``, ``MEASure:VOLTage:DC?`` and the ``SYSTem:ERRor?`` queue.
* A vendor DUT-configuration channel (``:DUT:PARameter:...``,
  ``:DUT:FIRMware``, ``:DUT:SEED``, ``:DUT:SAMPle:PERiod``) used to push the
  firmware bundle's parameters to a configurable DUT. On a plain bench
  supply (where the firmware itself is flashed by the external flasher hook
  and the instrument only sources/measures) set ``send_params=False`` and
  only standard SCPI is sent.

Stimulus is applied point-by-point (set voltage, measure response), which is
the honest capability of PSU/DMM-class instruments; the effective sample
rate is therefore the case rate only for instruments that can keep up, and
the physics ``dt`` is told to the DUT so settling metrics stay meaningful.
For kHz hardware-timed acquisition use the NI-DAQmx backend.
"""
from __future__ import annotations

import math
import re
import socket
import threading
from typing import Self

from ..core.models import FirmwareBundle, TestCase
from .base import SafetyTrip
from .simulator import DEFAULT_PARAMS, MAX_OUTPUT, MAX_TEMPERATURE_C

DEFAULT_PORT = 5025  # LXI raw SCPI socket


class SCPIError(Exception):
    """Instrument reported an error via its SYSTem:ERRor? queue."""


class SCPIDevice:
    """DUT backend driving a SCPI bench instrument over TCP."""

    backend = "scpi"

    def __init__(self, host: str = "127.0.0.1", port: int = DEFAULT_PORT,
                 timeout_s: float = 5.0, send_params: bool = True,
                 max_voltage: float = 10.0, name: str = "") -> None:
        self.host = host
        self.port = int(port)
        self.timeout_s = float(timeout_s)
        self.send_params = send_params
        self.max_voltage = float(max_voltage)
        self.name = name
        self._sock: socket.socket | None = None
        self._buf = b""
        self._lock = threading.Lock()
        self._version = "unprovisioned"
        self._params = dict(DEFAULT_PARAMS)
        self._idn: str | None = None
        self._last_error: str | None = None
        self._connected = False

    # -- connection management ----------------------------------------------
    def connect(self) -> str:
        """Open the socket (if needed) and return the *IDN? identity."""
        with self._lock:
            return self._connect_locked()

    def _connect_locked(self) -> str:
        if self._sock is not None and self._idn:
            return self._idn
        self._close_locked()
        sock = socket.create_connection((self.host, self.port), timeout=self.timeout_s)
        sock.settimeout(self.timeout_s)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock = sock
        self._buf = b""
        try:
            self._idn = self._query_locked("*IDN?")
        except Exception:
            self._close_locked()
            raise
        self._connected = True
        self._last_error = None
        return self._idn

    def _close_locked(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
        self._sock = None
        self._connected = False

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def __enter__(self) -> Self:
        self.connect()
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # -- raw SCPI ------------------------------------------------------------
    def _send_locked(self, command: str) -> None:
        if "\n" in command or "\r" in command:
            # One command per line: embedded newlines would let untrusted
            # text (e.g. a firmware version) inject extra SCPI commands.
            raise ValueError("SCPI command must be a single line")
        if self._sock is None:
            self._connect_locked()
        assert self._sock is not None
        self._sock.sendall((command.strip() + "\n").encode("ascii"))

    def _readline_locked(self) -> str:
        assert self._sock is not None
        while b"\n" not in self._buf:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise ConnectionError("instrument closed the SCPI socket")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return line.decode("ascii", "replace").strip()

    def _query_locked(self, command: str) -> str:
        self._send_locked(command)
        return self._readline_locked()

    def _transact(self, command: str, query: bool) -> str | None:
        """Send (and optionally read a reply), reconnecting once on failure."""
        with self._lock:
            for attempt in (1, 2):
                try:
                    if query:
                        return self._query_locked(command)
                    self._send_locked(command)
                    return None
                except (OSError, ConnectionError) as exc:
                    self._last_error = str(exc)
                    self._close_locked()
                    if attempt == 2:
                        raise ConnectionError(
                            f"SCPI instrument at {self.host}:{self.port} "
                            f"unreachable: {exc}") from exc
                    self._connect_locked()  # reconnect, then retry the command
            return None  # pragma: no cover

    def command(self, command: str) -> None:
        self._transact(command, query=False)

    def query(self, command: str) -> str:
        result = self._transact(command, query=True)
        assert result is not None
        return result

    def identify(self) -> str:
        return self.connect()

    def check_errors(self) -> None:
        """Drain the error queue; raise SCPIError on the first real error."""
        for _ in range(16):
            reply = self.query("SYSTem:ERRor?")
            code = reply.split(",", 1)[0].strip()
            try:
                number = int(float(code))
            except ValueError:
                raise SCPIError(f"unparsable error-queue reply: {reply!r}") from None
            if number == 0:
                return
            raise SCPIError(f"instrument error {reply}")
        raise SCPIError("error queue did not drain after 16 reads")

    # -- stimulus / measurement ----------------------------------------------
    def set_stimulus_voltage(self, volts: float) -> None:
        if abs(volts) > self.max_voltage:
            raise SafetyTrip(
                f"stimulus {volts:.3f} V exceeds station limit {self.max_voltage} V")
        self.command(f"SOURce:VOLTage {volts:.6f}")

    def measure_voltage(self) -> float:
        return float(self.query("MEASure:VOLTage:DC?"))

    def temperature_c(self) -> float | None:
        if not self.send_params:
            return None
        try:
            return float(self.query(":DUT:TEMPerature?"))
        except (ValueError, ConnectionError, SCPIError):
            return None

    # -- DUT interface ---------------------------------------------------------
    def load_firmware(self, bundle: FirmwareBundle) -> None:
        if not bundle.verify():
            raise ValueError(f"checksum mismatch for firmware {bundle.version}; refusing to flash")
        self.connect()
        self._params = {**DEFAULT_PARAMS, **bundle.params}
        if self.send_params:
            p = self._params
            safe_version = re.sub(r"[^A-Za-z0-9._+\-]", "_", bundle.version)
            self.command(f':DUT:FIRMware "{safe_version}"')
            self.command(f":DUT:PARameter:GAIN {p['gain']:.6f}")
            self.command(f":DUT:PARameter:OFFSet {p['offset']:.6f}")
            self.command(f":DUT:PARameter:TAU {p['time_constant_s']:.6f}")
            self.command(f":DUT:PARameter:NOISe {p['noise_std']:.6f}")
            self.command(f":DUT:PARameter:SATuration {p['saturation']:.6f}")
            self.command(f":DUT:PARameter:TEMPerature {p['temperature_c']:.3f}")
            self.check_errors()
        self.command("OUTPut ON")
        self._version = bundle.version

    def current_version(self) -> str:
        return self._version

    def health(self) -> dict:
        status = "down"
        idn = self._idn
        temp = None
        try:
            idn = self.connect()
            temp = self.temperature_c()
            status = "connected"
        except (OSError, ConnectionError, SCPIError) as exc:
            self._last_error = str(exc)
            status = "down" if idn is None else "degraded"
        return {
            "backend": self.backend,
            "connection": status,
            "simulated": False,
            "identity": idn or self.name or f"SCPI instrument {self.host}:{self.port}",
            "host": self.host,
            "port": self.port,
            "firmware": self._version,
            "temperature_c": temp,
            "last_error": self._last_error,
        }

    def run_stimulus(self, case: TestCase, seed: int) -> list[float]:
        if abs(case.amplitude) > self.max_voltage:
            raise SafetyTrip(
                f"case amplitude {case.amplitude} V exceeds station limit "
                f"{self.max_voltage} V")
        self.connect()
        temp = self.temperature_c()
        if temp is not None and temp > MAX_TEMPERATURE_C:
            raise SafetyTrip(
                f"over-temperature interlock: {temp:.1f}C > {MAX_TEMPERATURE_C}C")
        n = max(1, int(case.duration_s * case.sample_rate_hz))
        dt = 1.0 / case.sample_rate_hz
        if self.send_params:
            self.command(f":DUT:SAMPle:PERiod {dt:.9f}")
            self.command(f":DUT:SEED {int(seed)}")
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
                self.command("OUTPut OFF")
                raise SafetyTrip(
                    f"over-current interlock: output {sample:.2f} exceeded {MAX_OUTPUT}")
            out.append(sample)
        if self.send_params:
            self.check_errors()
        return out
