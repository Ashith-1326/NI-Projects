"""Domain models. Stdlib-only so the core runs on any test station."""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class Severity(str, Enum):
    PASS = "PASS"
    WARN = "WARN"
    FAIL = "FAIL"
    CRITICAL = "CRITICAL"


class RunStatus(str, Enum):
    PASSED = "PASSED"
    FAILED = "FAILED"
    ABORTED_SAFETY = "ABORTED_SAFETY"
    ERROR = "ERROR"


@dataclass
class FirmwareBundle:
    """A versioned, checksummed DUT configuration/firmware bundle.

    On real hardware `params` would be replaced by a binary image + config;
    the checksum, versioning and rollback semantics are identical.
    """

    version: str
    params: dict[str, float] = field(default_factory=dict)
    notes: str = ""
    checksum: str = ""
    signature: str = ""  # optional HMAC-SHA256 over the checksum

    def compute_checksum(self) -> str:
        payload = json.dumps(
            {"version": self.version, "params": self.params}, sort_keys=True
        ).encode()
        return hashlib.sha256(payload).hexdigest()

    def seal(self) -> FirmwareBundle:
        self.checksum = self.compute_checksum()
        return self

    def verify(self) -> bool:
        return bool(self.checksum) and self.checksum == self.compute_checksum()

    def sign(self, key: str) -> FirmwareBundle:
        """HMAC-sign the sealed bundle (production: key in a secrets manager)."""
        self.seal()
        self.signature = hmac.new(key.encode(), self.checksum.encode(),
                                  hashlib.sha256).hexdigest()
        return self

    def verify_signature(self, key: str) -> bool:
        if not self.signature or not self.verify():
            return False
        expected = hmac.new(key.encode(), self.checksum.encode(),
                            hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, self.signature)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FirmwareBundle:
        params = {str(k): float(v) for k, v in data.get("params", {}).items()}
        if len(params) > 64 or not all(math.isfinite(v) for v in params.values()):
            raise ValueError("bundle params must be finite numbers (max 64)")
        return cls(
            version=str(data["version"]),
            params=params,
            notes=str(data.get("notes", "")),
            checksum=str(data.get("checksum", "")),
            signature=str(data.get("signature", "")),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Assertion:
    metric: str
    # Absolute limits (either may be omitted)
    min_value: float | None = None
    max_value: float | None = None
    # Allowed deviation from the golden baseline, in percent
    max_delta_pct: float | None = None
    critical: bool = False


@dataclass
class TestCase:
    id: str
    name: str
    stimulus: str = "step"  # step | sine | ramp | dc
    amplitude: float = 1.0
    frequency_hz: float = 10.0
    duration_s: float = 0.5
    sample_rate_hz: int = 1000
    assertions: list[Assertion] = field(default_factory=list)
    retries: int = 0
    timeout_s: float = 10.0
    tags: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TestCase:
        data = dict(data)
        data["assertions"] = [Assertion(**a) for a in data.get("assertions", [])]
        return cls(**data)


@dataclass
class TestSuite:
    name: str
    cases: list[TestCase]
    description: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TestSuite:
        return cls(
            name=data["name"],
            description=data.get("description", ""),
            cases=[TestCase.from_dict(c) for c in data["cases"]],
        )


@dataclass
class CaseResult:
    case_id: str
    name: str
    severity: Severity
    metrics: dict[str, float]
    failures: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    attempts: int = 1
    duration_s: float = 0.0
    samples_preview: list[float] = field(default_factory=list)  # downsampled, for reports

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["severity"] = self.severity.value
        return d


@dataclass
class RunResult:
    suite: str
    firmware_version: str
    status: RunStatus
    cases: list[CaseResult]
    run_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    started_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    baseline_version: str | None = None

    @property
    def passed(self) -> int:
        return sum(1 for c in self.cases if c.severity in (Severity.PASS, Severity.WARN))

    @property
    def failed(self) -> int:
        return len(self.cases) - self.passed

    @property
    def has_critical(self) -> bool:
        return any(c.severity is Severity.CRITICAL for c in self.cases)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "suite": self.suite,
            "firmware_version": self.firmware_version,
            "baseline_version": self.baseline_version,
            "status": self.status.value,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "passed": self.passed,
            "failed": self.failed,
            "has_critical": self.has_critical,
            "cases": [c.to_dict() for c in self.cases],
        }
