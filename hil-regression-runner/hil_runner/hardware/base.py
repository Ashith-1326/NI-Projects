"""Hardware Abstraction Layer.

Every backend (simulator, NI-DAQmx, future PXI/VeriStand bridge) implements
this interface, so the runner, regression detector and rollback logic never
change when you move from a laptop to a real NI test station.
"""
from __future__ import annotations

from typing import Protocol

from ..core.models import FirmwareBundle, TestCase


class SafetyTrip(Exception):
    """Raised when a safety interlock aborts a run."""


class DeviceUnderTest(Protocol):
    def load_firmware(self, bundle: FirmwareBundle) -> None: ...
    def current_version(self) -> str: ...
    def run_stimulus(self, case: TestCase, seed: int) -> list[float]: ...
    def health(self) -> dict: ...
