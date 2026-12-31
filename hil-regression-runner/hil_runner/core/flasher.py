"""External firmware flasher hook.

Real stations flash the DUT with a vendor tool — OpenOCD, STM32CubeProgrammer,
J-Link, stm32flash, a TestStand step, a bootloader script. This hook runs
that tool as a subprocess with a command template:

    HIL_FLASH_CMD='openocd -f board/stm32f4discovery.cfg -c "program {file} verify reset exit"'
    HIL_FLASH_CMD='STM32_Programmer_CLI -c port=SWD -w {file} -v -rst'
    HIL_FLASH_CMD='JLinkExe -device STM32F407VG -if SWD -speed 4000 -CommanderScript {file}'
    HIL_FLASH_CMD='stm32flash -w {file} /dev/ttyUSB0'

``{file}`` is a temp file containing the firmware bundle JSON (for script
flashers) and ``{version}`` the bundle version. The command is split with
shlex and executed WITHOUT a shell. Output is captured for the audit log;
a non-zero exit or timeout raises FlashError, which blocks promotion and
triggers the rollback path in the deployment manager.

Disabled unless configured: with no command, deploys are simulated
(parameter load only) and health/UI say so honestly.
"""
from __future__ import annotations

import json
import re
import shlex
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .models import FirmwareBundle


class FlashError(Exception):
    """The external flasher failed or timed out."""


@dataclass
class FlashResult:
    command: str
    returncode: int
    output: str
    duration_s: float


class Flasher:
    def __init__(self, command_template: str, timeout_s: float = 120.0) -> None:
        if not command_template.strip():
            raise ValueError("flasher command template is empty")
        self.command_template = command_template
        self.timeout_s = float(timeout_s)

    def flash(self, bundle: FirmwareBundle) -> FlashResult:
        start = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="hil-flash-") as tmp:
            # Version is untrusted input: strip anything that could traverse
            # out of the temp dir, and substitute placeholders AFTER shlex
            # splitting so a version can never inject extra argv tokens.
            safe_version = re.sub(r"[^A-Za-z0-9._+\-]", "_", bundle.version)
            safe_version = safe_version.strip(".") or "bundle"
            bundle_file = Path(tmp) / f"firmware-{safe_version}.json"
            bundle_file.write_text(json.dumps(bundle.to_dict(), indent=2))
            argv = [token.replace("{file}", str(bundle_file))
                    .replace("{version}", bundle.version)
                    for token in shlex.split(self.command_template)]
            rendered = " ".join(argv)
            if not argv:
                raise FlashError("flasher command rendered to nothing")
            try:
                proc = subprocess.run(argv, check=False, capture_output=True, text=True,
                                      timeout=self.timeout_s)
            except subprocess.TimeoutExpired as exc:
                raise FlashError(
                    f"flasher timed out after {self.timeout_s:.0f}s") from exc
            except OSError as exc:
                raise FlashError(f"flasher could not start ({argv[0]}): {exc}") from exc
        output = (proc.stdout + proc.stderr).strip()
        result = FlashResult(rendered, proc.returncode, output,
                             time.monotonic() - start)
        if proc.returncode != 0:
            tail = output[-500:] if output else "(no output)"
            raise FlashError(
                f"flasher exited {proc.returncode} for {bundle.version}: {tail}")
        return result
