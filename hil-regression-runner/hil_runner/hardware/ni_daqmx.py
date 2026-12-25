"""NI-DAQmx backend for real NI hardware (PXI / cDAQ / USB-DAQ).

Install with:  pip install "hil-regression-runner[ni]"
Requires NI-DAQmx drivers on the test station. The runner code above this
layer is identical to the simulator path — only stimulus generation (AO)
and acquisition (AI) touch hardware.
"""
from __future__ import annotations

import math

from ..core.models import FirmwareBundle, TestCase


class NIDAQmxDevice:
    def __init__(self, ao_channel: str = "Dev1/ao0", ai_channel: str = "Dev1/ai0") -> None:
        try:
            import nidaqmx  # noqa: F401
        except ImportError as exc:
            raise RuntimeError(
                "nidaqmx is not installed. Install NI-DAQmx drivers, then "
                'pip install "hil-regression-runner[ni]". '
                "Use --backend simulator for hardware-free runs."
            ) from exc
        self.ao_channel = ao_channel
        self.ai_channel = ai_channel
        self._version = "unprovisioned"

    def load_firmware(self, bundle: FirmwareBundle) -> None:
        if not bundle.verify():
            raise ValueError(f"checksum mismatch for firmware {bundle.version}")
        # On a real station this is where the DUT is flashed / configured
        # (e.g. via NI VeriStand, TestStand step, or the DUT's bootloader).
        self._version = bundle.version

    def current_version(self) -> str:
        return self._version

    def health(self) -> dict:
        return {"backend": "ni-daqmx", "connection": "connected", "simulated": False,
                "identity": f"NI-DAQmx {self.ao_channel} -> {self.ai_channel}",
                "ao": self.ao_channel, "ai": self.ai_channel,
                "firmware": self._version, "temperature_c": None}

    def run_stimulus(self, case: TestCase, seed: int) -> list[float]:
        import nidaqmx
        from nidaqmx.constants import AcquisitionType

        n = max(1, int(case.duration_s * case.sample_rate_hz))
        waveform = []
        for i in range(n):
            t = i / case.sample_rate_hz
            if case.stimulus == "sine":
                waveform.append(case.amplitude * math.sin(2 * math.pi * case.frequency_hz * t))
            elif case.stimulus == "ramp":
                waveform.append(case.amplitude * min(1.0, t / case.duration_s))
            else:  # step / dc
                waveform.append(case.amplitude)

        with nidaqmx.Task() as ao, nidaqmx.Task() as ai:
            ao.ao_channels.add_ao_voltage_chan(self.ao_channel)
            ai.ai_channels.add_ai_voltage_chan(self.ai_channel)
            for task in (ao, ai):
                task.timing.cfg_samp_clk_timing(
                    rate=case.sample_rate_hz,
                    sample_mode=AcquisitionType.FINITE,
                    samps_per_chan=n,
                )
            ao.write(waveform, auto_start=False)
            ai.start()
            ao.start()
            samples = ai.read(number_of_samples_per_channel=n, timeout=case.timeout_s)
            ao.stop()
            ai.stop()
        return [float(s) for s in samples]
