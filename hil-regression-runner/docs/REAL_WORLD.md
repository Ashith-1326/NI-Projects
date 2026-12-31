# Running on a real station

This is station software, not a demo with a hardware-shaped hole. The same
deploy → regression-gate → auto-rollback loop runs against four backends,
selected once per station in `station.json` (examples in
[`examples/station/`](../examples/station/)) or by environment variable.
Everything above the hardware abstraction layer — runner, regression
detector, rollback state machine, dashboard, audit — is identical.

| Backend | Transport | Typical station | Extra install |
|---|---|---|---|
| `simulator` | in-process physics model | CI, laptop, training | none |
| `ni-daqmx` | NI-DAQmx AO/AI, hardware-timed | PXI / cDAQ / USB-DAQ (NI) | `pip install ".[ni]"` + NI drivers |
| `scpi` | SCPI over TCP, port 5025 | Keysight / Tektronix / Rigol bench supply, SMU, DMM | none (stdlib sockets) |
| `modbus` | Modbus TCP, port 502 | Emerson / industrial PLC, drive, controller | none (stdlib sockets) |

The dashboard **Station** panel and `GET /api/health` always report which
backend is active, whether the instrument is connected / degraded / down,
its identity (`*IDN?` for SCPI, device word + unit for Modbus), and whether
the flasher, webhook, scheduler and API auth are configured. A simulated
DUT is labelled as simulated. Nothing pretends to be hardware.

## 1. Station PC setup

```bash
git clone <this-repo> && cd hil-regression-runner
pip install ".[api]"                 # core itself is stdlib-only
cp examples/station/scpi-bench.json station.json   # edit host/flasher
hil-runner serve --port 8000         # dashboard + API on the station PC
```

Or headless, from CI / TestStand / a scheduled task (exit code 0 =
promoted, 2 = rolled back, JUnit XML for the test executive):

```bash
hil-runner --station station.json deploy \
  --suite examples/suites/motor_controller.json \
  --firmware builds/v1.2.0.json --junit results.xml
```

## 2. Wiring / topology per backend

### NI DAQ (PXI / cDAQ / USB-DAQ)
- AO channel → DUT stimulus input; DUT output → AI channel; common ground.
- `station.json`: `"backend": "ni-daqmx"`, set `ao_channel` / `ai_channel`
  (e.g. `PXI1Slot2/ao0`). Acquisition is hardware-timed finite sampling.
- Firmware itself is flashed by the flasher hook (below) or your existing
  TestStand/VeriStand step; this runner gates the result.

### SCPI bench instrument
- Instrument and station PC on the same LAN; note the instrument's IP
  (front panel → LAN settings). Raw SCPI socket is port **5025** on
  Keysight/Tektronix/Rigol LXI instruments.
- Supply output → DUT input; DUT output → instrument measurement input
  (SMU sense / DMM), or use the DUT's own SCPI interface if it has one.
- Driver sends standard SCPI (`*IDN?`, `SOURce:VOLTage`, `OUTPut ON`,
  `MEASure:VOLTage:DC?`, `SYSTem:ERRor?` queue checks) with timeouts and
  automatic reconnect.
- `"send_params": true` also pushes the bundle parameters over a vendor
  `:DUT:PARameter:*` channel (configurable DUTs). For a plain bench supply
  where firmware is flashed externally and parameters are physical, set
  `"send_params": false` — then only standard SCPI is sent.
- Stimulus is set/measured point-by-point, which suits PSU/SMU/DMM-class
  instruments. For kHz hardware-timed capture, use the NI-DAQmx backend.

### Modbus TCP PLC / controller
- PLC on the station LAN, Modbus TCP port **502**, note the unit id.
- Map the registers in `station.json` to your PLC program (defaults:
  holding 1 = stimulus mV, 2–3 = seed, 4 = sample period µs, 10–15 =
  parameter block; input 0 = measurement mV, 1 = temperature, 2 = status).
  Scaling (counts per volt) is configurable for both directions.
- Driver implements MBAP framing, FC03/04 reads, FC06/16 writes and
  exception-response decoding in stdlib code — no Modbus library needed.
- Writing the stimulus register advances the DUT one sample period;
  reading the measurement register returns the output, matching a PLC
  scan-cycle cadence.

## 3. Flashing real firmware (external flasher hook)

Set a command template; `{file}` is a temp file with the bundle JSON and
`{version}` the bundle version. It runs without a shell, with a timeout,
and its output lands in the audit log. **A failed flash blocks promotion
and triggers the same rollback + verification path as a regression.**

```bash
# OpenOCD (STM32)
export HIL_FLASH_CMD='openocd -f board/stm32f4discovery.cfg -c "program {file} verify reset exit"'
# STM32CubeProgrammer
export HIL_FLASH_CMD='STM32_Programmer_CLI -c port=SWD -w {file} -v -rst'
# SEGGER J-Link
export HIL_FLASH_CMD='JLinkExe -device STM32F407VG -if SWD -speed 4000 -CommanderScript {file}'
# UART bootloader
export HIL_FLASH_CMD='stm32flash -w {file} /dev/ttyUSB0'
export HIL_FLASH_TIMEOUT_S=180
```

Point `{file}` at your real image path convention by wrapping your vendor
tool in a small script that reads the bundle JSON (version, checksum,
signature) and flashes the matching binary from your artifact store —
that script is also the right place to verify the HMAC signature before
programming. With no flasher configured, deploys are parameter-load only
and the UI/health say "Flasher: Not configured".

## 4. Auth, alerts, scheduled runs

```bash
export HIL_API_KEY='<long random secret>'     # mutating endpoints require X-API-Key
export HIL_WEBHOOK_URL='https://hooks.slack.com/services/...'   # or Teams webhook
export HIL_SCHEDULE_MINUTES=60                # re-run suite hourly vs active firmware
```

- **Auth:** reads stay open for dashboards/monitors; every POST
  (deploy/baseline/rollback/reset/demo/repeatability) requires the
  `X-API-Key` header (constant-time compared) when `HIL_API_KEY` is set.
  On a non-simulator backend or with a flasher configured, mutations fail
  closed (503) until the key is set — only the public simulator demo runs
  keyless. The dashboard prompts once per tab and keeps the key in
  `sessionStorage`, never `localStorage`. See `SECURITY.md`.
- **Webhooks:** JSON POST on baseline / promotion / auto-rollback /
  manual rollback / flash failure / scheduled regression, with a
  Slack/Teams-compatible `text` field plus structured fields.
  Fire-and-forget with timeout; a dead webhook is audited, never fatal.
- **Scheduled runs:** catches drift between deploys (degrading DUT, swapped
  cable, thermal problem). Runs are recorded and audited like deploy runs;
  a regression fires the webhook. Run this in the station-PC process,
  not on serverless.

## 5. Safety interlocks

- Stimulus amplitude is clamped by `max_voltage` per backend (default
  10 V); a case beyond the limit trips before anything is sourced.
- Over-temperature (> 95 °C reported by the DUT) aborts the run as
  `ABORTED_SAFETY`; over-output (> 12) aborts and, on SCPI, switches the
  output off.
- Firmware bundles are SHA-256 sealed and verified before flashing;
  optional HMAC signing (`HIL_SIGNING_KEY`) rejects unsigned/forged builds.
- A failing build can never become the golden baseline, and rollback is
  always re-verified with a full suite run.

## 6. Verifying without hardware (simulated instruments)

The repo ships simulated instruments that speak the **real protocols** on
real TCP sockets, in front of the physics model:

```bash
hil-runner sim-instrument --protocol scpi   --port 5025
hil-runner sim-instrument --protocol modbus --port 502
# then, in another shell:
hil-runner --backend scpi   --instrument-host 127.0.0.1 deploy --suite ... --firmware ...
```

CI does exactly this: the production SCPI/Modbus drivers run the full
baseline → regressed → rollback → promote loop over TCP against these
servers, including error-queue and exception-response paths.

## Honest limits

- Protocol code is tested end-to-end over TCP against simulated
  instruments; **physical validation on your specific instrument/PLC/DAQ
  is still required per site** (command dialects vary: e.g. some supplies
  want `SOURce:VOLTage:LEVel`, some PLCs use 32-bit float registers —
  both are station-config/driver adjustments, not architecture changes).
- SCPI/Modbus stimulus is point-by-point; effective sample rate is bounded
  by instrument/PLC response. Hardware-timed kHz capture is the NI-DAQmx
  backend's job.
- One DUT per station process today; parallel multi-slot execution is on
  the roadmap.
