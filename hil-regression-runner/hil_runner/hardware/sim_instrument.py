"""Simulated bench instruments speaking the real wire protocols.

These are threaded TCP servers that implement SCPI (port 5025 style) and
Modbus TCP (port 502 style) in front of the same physics model as the
in-process simulator. Their purpose is verification: the production
drivers in ``scpi.py`` / ``modbus.py`` can be exercised end-to-end over
real sockets in CI, on a laptop, and in training — with framing, error
queues, exception responses and reconnect behaviour all genuinely on the
wire. Only the last metre (a physical instrument/PLC) is substituted.

Run one standalone for bench work:

    hil-runner sim-instrument --protocol scpi   --port 5025
    hil-runner sim-instrument --protocol modbus --port 502
"""
from __future__ import annotations

import random
import socket
import socketserver
import struct
import threading

from .modbus import DEFAULT_REGISTERS
from .simulator import DEFAULT_PARAMS


class _PhysicsDUT:
    """First-order DUT stepped one sample at a time by the instrument."""

    def __init__(self, params: dict | None = None) -> None:
        self.params = {**DEFAULT_PARAMS, **(params or {})}
        self.version = "unprovisioned"
        self.period_s = 0.001
        self.output_on = True
        self._y = 0.0
        self._t = 0.0
        self._rng = random.Random(0)
        self.lock = threading.Lock()

    def reset_state(self, seed: int = 0) -> None:
        self._y = 0.0
        self._t = 0.0
        self._rng = random.Random(seed)

    def step(self, stimulus: float) -> float:
        with self.lock:
            p = self.params
            x = stimulus if self.output_on else 0.0
            dt = self.period_s
            alpha = dt / (p["time_constant_s"] + dt)
            target = p["gain"] * x + p["offset"] + p["thermal_drift_per_s"] * self._t
            self._y += alpha * (target - self._y)
            self._t += dt
            sample = max(-p["saturation"], min(p["saturation"], self._y))
            return sample + self._rng.gauss(0.0, p["noise_std"])


# ---------------------------------------------------------------------------
# SCPI instrument server
# ---------------------------------------------------------------------------
class _SCPIHandler(socketserver.StreamRequestHandler):
    def setup(self) -> None:
        super().setup()
        self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def handle(self) -> None:
        server: SimulatedSCPIInstrument = self.server  # type: ignore[assignment]
        dut = server.dut
        errors: list[tuple[int, str]] = []
        source_v = 0.0
        for raw in self.rfile:
            line = raw.decode("ascii", "replace").strip()
            if not line:
                continue
            upper = line.upper()
            reply: str | None = None
            try:
                if upper == "*IDN?":
                    reply = server.idn
                elif upper == "*RST":
                    with dut.lock:
                        dut.params = dict(DEFAULT_PARAMS)
                        dut.reset_state()
                elif upper == "*CLS":
                    errors.clear()
                elif upper.startswith("SYST") and "ERR" in upper and upper.endswith("?"):
                    if errors:
                        code, msg = errors.pop(0)
                        reply = f'{code},"{msg}"'
                    else:
                        reply = '0,"No error"'
                elif upper.startswith("SOUR") and "VOLT" in upper:
                    if upper.endswith("?"):
                        reply = f"{source_v:.6f}"
                    else:
                        source_v = float(line.split()[-1])
                elif upper.startswith("OUTP"):
                    dut.output_on = upper.rsplit(None, 1)[-1] in ("ON", "1")
                elif upper.startswith("MEAS"):
                    reply = f"{dut.step(source_v):.6f}"
                elif upper.startswith((":DUT:PAR", "DUT:PAR")):
                    parts = line.replace(":", " ").split()
                    # :DUT:PARameter:GAIN 1.18 -> [DUT, PARameter, GAIN, 1.18]
                    name = parts[2].upper()
                    value = float(parts[3])
                    mapping = {"GAIN": "gain", "OFFSET": "offset", "TAU": "time_constant_s",
                               "NOISE": "noise_std", "SATURATION": "saturation",
                               "TEMPERATURE": "temperature_c"}
                    # SCPI short forms: OFFS, SAT, TEMP
                    mapping.update({"OFFS": "offset", "SAT": "saturation",
                                    "TEMP": "temperature_c"})
                    if name in mapping:
                        with dut.lock:
                            dut.params[mapping[name]] = value
                    else:
                        errors.append((-113, "Undefined header"))
                elif upper.startswith((":DUT:FIRM", "DUT:FIRM")):
                    dut.version = line.split(None, 1)[1].strip().strip('"')
                elif upper.startswith((":DUT:SEED", "DUT:SEED")):
                    with dut.lock:
                        dut.reset_state(int(float(line.split()[-1])))
                elif "SAMP" in upper and "PER" in upper:
                    dut.period_s = float(line.split()[-1])
                elif "TEMPERATURE?" in upper or "TEMP?" in upper:
                    reply = f"{dut.params['temperature_c']:.3f}"
                else:
                    errors.append((-113, "Undefined header"))
            except (ValueError, IndexError):
                errors.append((-104, "Data type error"))
            if reply is not None:
                self.wfile.write((reply + "\n").encode("ascii"))


class SimulatedSCPIInstrument(socketserver.ThreadingTCPServer):
    """Threaded TCP server behaving like a SCPI bench instrument + DUT."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, host: str = "127.0.0.1", port: int = 5025,
                 params: dict | None = None,
                 idn: str = "HIL-Sim,SCPI-DUT-1000,SN0001,1.0") -> None:
        self.dut = _PhysicsDUT(params)
        self.idn = idn
        super().__init__((host, port), _SCPIHandler)
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self.server_address[1]

    def start(self) -> SimulatedSCPIInstrument:
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


# ---------------------------------------------------------------------------
# Modbus device server
# ---------------------------------------------------------------------------
_BANK_SIZE = 256


class _ModbusHandler(socketserver.BaseRequestHandler):
    def setup(self) -> None:
        self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def handle(self) -> None:
        server: SimulatedModbusDevice = self.server  # type: ignore[assignment]
        while True:
            header = self._recv_exact(7)
            if header is None:
                return
            tid, _proto, length, unit = struct.unpack(">HHHB", header)
            pdu = self._recv_exact(length - 1)
            if pdu is None:
                return
            response = server.process_pdu(pdu)
            frame = struct.pack(">HHHB", tid, 0, len(response) + 1, unit) + response
            self.request.sendall(frame)

    def _recv_exact(self, count: int) -> bytes | None:
        data = b""
        while len(data) < count:
            chunk = self.request.recv(count - len(data))
            if not chunk:
                return None
            data += chunk
        return data


class SimulatedModbusDevice(socketserver.ThreadingTCPServer):
    """Threaded TCP server behaving like a Modbus TCP controller + DUT."""

    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, host: str = "127.0.0.1", port: int = 502,
                 params: dict | None = None, unit_id: int = 1,
                 registers: dict | None = None) -> None:
        self.dut = _PhysicsDUT(params)
        self.unit_id = unit_id
        self.registers = {**DEFAULT_REGISTERS, **(registers or {})}
        self.holding = [0] * _BANK_SIZE
        self.input_regs = [0] * _BANK_SIZE
        self.holding[self.registers["identity"]] = 0x4849  # "HI"
        self._last_measurement = 0.0
        self._lock = threading.Lock()
        super().__init__((host, port), _ModbusHandler)
        self._thread: threading.Thread | None = None
        self._sync_params_to_registers()
        self._sync_inputs()

    @property
    def port(self) -> int:
        return self.server_address[1]

    def start(self) -> SimulatedModbusDevice:
        self._thread = threading.Thread(target=self.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self.shutdown()
        self.server_close()

    # -- register helpers ------------------------------------------------------
    def _sync_params_to_registers(self) -> None:
        p = self.dut.params
        base = self.registers["params_base"]
        values = [round(p["gain"] * 1000), round(p["offset"] * 1000),
                  round(p["time_constant_s"] * 1000), round(p["noise_std"] * 1_000_000),
                  round(p["saturation"] * 1000), round(p["temperature_c"] * 10)]
        for i, v in enumerate(values):
            self.holding[base + i] = v & 0xFFFF

    def _sync_inputs(self) -> None:
        self.input_regs[self.registers["measurement"]] = \
            round(self._last_measurement * 1000) & 0xFFFF
        self.input_regs[self.registers["temperature"]] = \
            round(self.dut.params["temperature_c"] * 10) & 0xFFFF
        self.input_regs[self.registers["status"]] = 1  # ready

    def _apply_holding_write(self, address: int, value: int) -> None:
        signed = value - 0x10000 if value & 0x8000 else value
        regs = self.registers
        if address == regs["stimulus"]:
            self._last_measurement = self.dut.step(signed / 1000.0)
            self._sync_inputs()
        elif address == regs["period_us"]:
            self.dut.period_s = max(value, 1) / 1_000_000.0
        elif address in (regs["seed"], regs["seed"] + 1):
            seed = (self.holding[regs["seed"]] << 16) | self.holding[regs["seed"] + 1]
            with self.dut.lock:
                self.dut.reset_state(seed)
        elif regs["params_base"] <= address < regs["params_base"] + 6:
            base = regs["params_base"]
            raw = [self.holding[base + i] for i in range(6)]
            signed_raw = [v - 0x10000 if v & 0x8000 else v for v in raw]
            with self.dut.lock:
                self.dut.params.update({
                    "gain": raw[0] / 1000.0,
                    "offset": signed_raw[1] / 1000.0,
                    "time_constant_s": max(raw[2], 1) / 1000.0,
                    "noise_std": raw[3] / 1_000_000.0,
                    "saturation": raw[4] / 1000.0,
                    "temperature_c": signed_raw[5] / 10.0,
                })
            self._sync_inputs()

    # -- PDU processing ------------------------------------------------------------
    def process_pdu(self, pdu: bytes) -> bytes:
        if not pdu:
            return bytes([0x80, 1])
        function = pdu[0]
        with self._lock:
            try:
                if function in (3, 4):
                    address, count = struct.unpack(">HH", pdu[1:5])
                    bank = self.holding if function == 3 else self.input_regs
                    if count < 1 or count > 125 or address + count > _BANK_SIZE:
                        return bytes([function | 0x80, 2])  # illegal data address
                    payload = b"".join(struct.pack(">H", bank[address + i])
                                        for i in range(count))
                    return bytes([function, len(payload)]) + payload
                if function == 6:
                    address, value = struct.unpack(">HH", pdu[1:5])
                    if address >= _BANK_SIZE:
                        return bytes([function | 0x80, 2])
                    self.holding[address] = value
                    self._apply_holding_write(address, value)
                    return pdu[:5]
                if function == 16:
                    address, count, byte_count = struct.unpack(">HHB", pdu[1:6])
                    if address + count > _BANK_SIZE or byte_count != count * 2:
                        return bytes([function | 0x80, 2])
                    values = struct.unpack(f">{count}H", pdu[6:6 + byte_count])
                    for i, value in enumerate(values):
                        self.holding[address + i] = value
                    for i, value in enumerate(values):
                        self._apply_holding_write(address + i, value)
                    return struct.pack(">BHH", 16, address, count)
                return bytes([function | 0x80, 1])  # illegal function
            except struct.error:
                return bytes([function | 0x80, 3])  # illegal data value


def serve_sim_instrument(protocol: str, host: str = "0.0.0.0", port: int | None = None) -> int:
    """Blocking entry point used by `hil-runner sim-instrument`."""
    if protocol == "scpi":
        server = SimulatedSCPIInstrument(host, 5025 if port is None else port)
        label = f"SCPI instrument (IDN: {server.idn})"
    elif protocol == "modbus":
        server = SimulatedModbusDevice(host, 502 if port is None else port)
        label = "Modbus TCP device (unit 1)"
    else:
        raise ValueError(f"unknown protocol {protocol!r}; choose scpi or modbus")
    print(f"Simulated {label} listening on {host}:{server.port} — Ctrl-C to stop", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")
    finally:
        server.server_close()
    return 0
