"""Load suites / firmware bundles from JSON (or YAML if PyYAML is installed)."""
from __future__ import annotations

import json
from pathlib import Path

from .models import FirmwareBundle, TestSuite


def _load(path: str | Path) -> dict:
    path = Path(path)
    text = path.read_text()
    if path.suffix in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError as exc:
            raise RuntimeError('PyYAML required for YAML files: pip install "hil-regression-runner[yaml]"') from exc
        return yaml.safe_load(text)
    return json.loads(text)


def load_suite(path: str | Path) -> TestSuite:
    return TestSuite.from_dict(_load(path))


def load_firmware(path: str | Path) -> FirmwareBundle:
    bundle = FirmwareBundle.from_dict(_load(path))
    if not bundle.checksum:
        bundle.seal()  # authoring convenience; production bundles arrive pre-sealed
    return bundle
