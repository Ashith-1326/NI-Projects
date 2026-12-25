"""Locate bundled examples/ + public/ across repo, Docker, and installed layouts."""
from __future__ import annotations

import os
from pathlib import Path


def find_root() -> Path:
    candidates = [os.environ.get("HIL_ROOT"), str(Path.cwd()), "/app",
                  str(Path(__file__).resolve().parent.parent),
                  str(Path(__file__).resolve().parent)]
    for c in candidates:
        if c and (Path(c) / "examples/suites/motor_controller.json").exists():
            return Path(c)
    return Path(__file__).resolve().parent.parent
