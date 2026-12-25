# Hardware-in-the-Loop (HIL) Regression Runner with Auto-Rollback

**▶ Live demo:** [https://hil-regression-runner.onrender.com/?demo=1](https://hil-regression-runner.onrender.com/?demo=1) — watch a regressed build get caught and auto-rolled-back. (Free tier: first load may take ~50s to wake.)

Station software that gates firmware/config deployments to a Device Under
Test (DUT): every candidate build is flashed, run through a
hardware-in-the-loop regression suite against a golden baseline, and either
**promoted** to last-known-good or **automatically rolled back** — with the
rollback re-verified and the whole incident recorded in an audit log.

Built for the NI / Emerson test & measurement world. One runner, four DUT
backends selected per station (`station.json`): physics simulator for CI,
**NI-DAQmx** for PXI/cDAQ, **SCPI-over-TCP** for Keysight/Tektronix/Rigol
bench instruments, and **Modbus TCP** for Emerson/industrial PLCs — plus an
external flasher hook (OpenOCD / STM32CubeProgrammer / J-Link), API-key
auth, webhook alerts and scheduled regression runs. Deployment guide for a
real station PC: **[docs/REAL_WORLD.md](docs/REAL_WORLD.md)**.

![Real HIL capture: known-good vs regressed firmware](docs/assets/demo.svg)

![Architecture](docs/assets/architecture.svg)

## The 60-second demo

```bash
git clone <this-repo> && cd hil-regression-runner
python -m hil_runner.cli demo        # no dependencies, Python 3.11+ stdlib only
```

What happens:

1. **Golden baseline** — known-good firmware `v1.0.0` is flashed and the 6-case
   motor-controller regression suite passes. Its metrics become the golden baseline.
2. **Regressed deploy** — `v1.1.0` (gain drift +18%, offset error, slower loop,
   5× noise) is deployed. The runner catches it on **all 6 cases**, e.g.
   `steady_state regressed 21.11% vs baseline (2.0007 → 2.4222, allowed 3%)`.
3. **Auto-rollback** — the system restores `v1.0.0`, re-runs the suite to verify
   the station is healthy again, and logs the incident.
4. **Fixed deploy** — `v1.1.1` passes and is **promoted** to last-known-good.

An HTML report with captured-signal sparklines is written to `hil_report.html`.

## Full-stack web app (frontend + backend + MongoDB)

The same engine ships as a deployable web product — this is the link that goes
on the resume:

- **Frontend** (`public/`) — dark test-lab dashboard: live deploy pipeline,
  preset builds, a **custom-build lab** (gain/offset/τ/noise sliders — engineer
  your own regression and watch the gate catch it), waveform captures per test
  case, run history and audit timeline.
- **Backend** (`hil_runner/api.py`) — FastAPI. One codebase runs locally,
  in Docker, and as a **Vercel serverless function** (`api/index.py`).
- **Database** — **MongoDB Atlas** via `MONGODB_URI` (runs, baselines,
  deployments, audit). Without it the app runs in in-memory demo mode, so the
  live link works instantly and becomes persistent when Atlas is connected.
- **Deploy guide:** [docs/DEPLOY.md](docs/DEPLOY.md) — Vercel + Atlas free
  tiers, ~10 minutes. Share `/?demo=1` to auto-play the full story.

```bash
docker compose up --build     # full stack + MongoDB → http://localhost:8000
```

## Backends: from CI to the station floor

| Backend | Transport | Where it runs | Verification |
|---|---|---|---|
| `simulator` | in-process physics model | CI, laptop | 33 automated tests |
| `ni-daqmx` | NI-DAQmx AO/AI, hardware-timed | NI PXI / cDAQ / USB-DAQ | adapter ready; per-site validation |
| `scpi` | SCPI over TCP :5025, `*IDN?`, error queue, reconnect | Keysight / Tektronix / Rigol bench | full deploy loop over TCP vs simulated instrument in CI |
| `modbus` | Modbus TCP :502, MBAP + FC03/04/06/16, exceptions | Emerson / industrial PLC | full deploy loop over TCP vs simulated device in CI |

```bash
cp examples/station/scpi-bench.json station.json   # edit instrument IP + flasher
hil-runner serve --port 8000                       # dashboard shows live station status
hil-runner sim-instrument --protocol modbus        # no PLC handy? real protocol, simulated device
```

Real deployment path: external flasher hook (`HIL_FLASH_CMD`, failure
blocks promotion and rolls back), `HIL_API_KEY` auth on mutating endpoints,
`HIL_WEBHOOK_URL` Slack/Teams alerts on rollback/promotion, and
`HIL_SCHEDULE_MINUTES` scheduled runs that catch drift between deploys.
Full wiring, register maps and flasher examples: [docs/REAL_WORLD.md](docs/REAL_WORLD.md).

## Why this is more than "run some tests"

| Problem in real HIL testing | How this project solves it |
|---|---|
| A build can be *in spec* yet still be a regression | Dual checks: absolute limits **and** % drift vs a golden baseline, with WARN at 70% of the drift budget |
| Noise makes results flaky / non-reproducible | Deterministic per-case seeds, identical across firmware versions — any delta is a real regression, not noise |
| Bad build reaches the station / customer | Deploy gate: candidate must pass the full suite or it is auto-rolled-back and the rollback is re-verified |
| Power loss mid-deploy corrupts state | Last-known-good pointer persisted atomically (write-temp + `os.replace`) |
| Tampered / corrupted firmware image | SHA-256 sealed bundles; checksum verified in the HAL before flashing |
| DUT overheats / over-currents during a test | Safety interlocks abort the run (`ABORTED_SAFETY`) and count as critical |
| "It worked on my bench" | Hardware Abstraction Layer: simulator, NI-DAQmx, SCPI bench instruments and Modbus PLCs share one interface; protocol drivers are CI-tested over real TCP against simulated instruments |
| CI can't read the results | JUnit XML output + exit codes (`0` promoted, `2` rolled back) for Jenkins / GitHub Actions / Azure DevOps |
| No traceability | MongoDB (Atlas) / SQLite / in-memory stores behind one interface; append-only audit log |
| "It passed once" proves nothing | **Cpk repeatability study** (30-unit population, worst-case Cpk 2.17) + **SPC trend charts** with baseline bands |
| One DUT type only | Three suites out of the box: motor controller, power supply, sensor front-end — selectable in the dashboard |
| Forged firmware could flash | Optional **HMAC-signed bundles**; unsigned/forged builds are rejected and audited |

## Architecture

```mermaid
flowchart LR
    CLI[CLI] --> DM[Deployment Manager]
    API[FastAPI + Dashboard] --> DM
    DM -->|flash candidate| HAL[Hardware Abstraction Layer]
    HAL --> SIM[Physics Simulator]
    HAL --> NI[NI-DAQmx<br/>PXI / cDAQ]
    HAL --> SCPI[SCPI bench instrument<br/>TCP :5025]
    HAL --> MB[Modbus PLC<br/>TCP :502]
    DM --> RUN[Runner: retries, timeouts,<br/>safety aborts, deterministic seeds]
    RUN --> MET[Metrics: steady-state, settling,<br/>overshoot, RMS, noise floor, freq]
    MET --> REG[Regression detector<br/>limits + baseline drift]
    REG -->|pass| PROM[Promote to<br/>last-known-good]
    REG -->|fail / critical| RB[Auto-rollback +<br/>verification run]
    DM --> DB[(MongoDB Atlas / SQLite:<br/>runs, deployments, audit)]
    RUN --> REP[HTML report / JUnit XML]
```

## Quickstart

```bash
# Core (stdlib only)
python -m hil_runner.cli demo
python -m hil_runner.cli baseline --suite examples/suites/motor_controller.json \
                                  --firmware examples/firmware/v1.0.0.json
python -m hil_runner.cli deploy   --suite examples/suites/motor_controller.json \
                                  --firmware examples/firmware/v1.1.0-regressed.json \
                                  --report report.html --junit results.xml
python -m hil_runner.cli history

# REST API + dashboard
pip install ".[api]"
python -m hil_runner.cli serve --port 8000     # http://localhost:8000  (/docs for OpenAPI)

# Docker (deployable anywhere)
docker compose up --build

# Tests + lint
pip install ".[dev]" && python -m pytest && ruff check hil_runner tests
```

### API

| Endpoint | Purpose |
|---|---|
| `GET /api/health` | Station + DUT health, active firmware |
| `POST /api/baseline` | Flash a trusted build, establish the golden baseline |
| `POST /api/deploy` · `POST /api/deploy-preset/{version}` · `POST /api/demo` | Deploy a candidate; auto-rolls back on any regression |
| `POST /api/rollback` · `POST /api/reset` | Manual rollback to last-known-good |
| `GET /api/runs`, `GET /api/runs/{id}` | Run history and full results |
| `GET /api/deployments`, `GET /api/audit` | Deployment + audit trail |
| `GET /` | Live dashboard (public/) |

## Writing your own suite

Suites are plain JSON (YAML supported with `pip install ".[yaml]"`). Each case
defines a stimulus (step / sine / ramp / DC), acquisition settings, and assertions:

```json
{
  "id": "step_response_2v",
  "stimulus": "step", "amplitude": 2.0,
  "duration_s": 0.5, "sample_rate_hz": 1000,
  "assertions": [
    {"metric": "steady_state", "min_value": 1.9, "max_value": 2.1,
     "max_delta_pct": 3.0, "critical": true},
    {"metric": "settling_time_s", "max_value": 0.35, "max_delta_pct": 25.0}
  ]
}
```

Metrics available: `mean`, `std`, `rms`, `min`, `max`, `peak_to_peak`,
`steady_state`, `steady_state_std` (noise floor), `steady_state_error_pct`,
`settling_time_s`, `overshoot_pct`, `freq_est_hz` (Schmitt-trigger estimator),
`snr_db`.

## Running on real hardware

```bash
pip install ".[ni]"        # plus NI-DAQmx drivers on the station
python -m hil_runner.cli --backend ni-daqmx deploy \
    --suite examples/suites/motor_controller.json \
    --firmware examples/firmware/v1.1.1.json
```

The NI backend generates stimulus on an analog-output channel and acquires
the DUT response on an analog-input channel with hardware-timed, finite
acquisition. The SCPI and Modbus drivers speak their wire protocols
directly (stdlib sockets, no VISA/Modbus library) and are exercised in CI
against simulated instruments implementing the real protocols over TCP.
Nothing above the HAL changes between backends. In an NI TestStand
environment, the CLI exit code / JUnit XML drop straight into a sequence
step. Wiring, register maps, flasher examples and safety interlocks:
[docs/REAL_WORLD.md](docs/REAL_WORLD.md).

> Honesty note: protocol code is verified over TCP against simulated
> instruments; validation on your specific physical instrument/PLC/DAQ is
> still required per site (see docs/REAL_WORLD.md, "Honest limits").

## Project structure

```
hil_runner/
  cli.py               # demo / baseline / deploy / run / history / serve
  api.py               # FastAPI service + dashboard
  core/
    models.py          # firmware bundles (SHA-256 sealed), suites, results
    metrics.py         # signal metrics from captured time series
    regression.py      # absolute limits + golden-baseline drift detection
    runner.py          # execution: retries, timeouts, safety aborts
    deployment.py      # deploy gate, promotion, auto-rollback state machine
    store.py           # SQLite store (local station / CLI)
    mongo_store.py     # MongoDB Atlas store + in-memory demo store
    report.py          # self-contained HTML report + JUnit XML
    loader.py          # JSON/YAML suite & firmware loading
  hardware/
    base.py            # HAL protocol + safety exception
    simulator.py       # physics-based DUT (gain/offset/τ/saturation/noise/drift)
    ni_daqmx.py        # NI PXI/cDAQ/USB-DAQ backend
    scpi.py            # SCPI-over-TCP bench instrument driver (stdlib sockets)
    modbus.py          # Modbus TCP driver: MBAP, FC03/04/06/16, exceptions
    sim_instrument.py  # simulated SCPI/Modbus instruments (real protocols, for CI)
  station.py           # station.json + env config, backend/flasher/webhook factory
  core/flasher.py      # external flasher hook (OpenOCD/J-Link/STM32Cube...)
  core/alerts.py       # webhook alerts (Slack/Teams JSON)
  core/scheduler.py    # scheduled regression runs vs active firmware
public/                # dashboard frontend (HTML/CSS/JS, no build step)
api/index.py           # Vercel serverless entry point
vercel.json            # /api/* → FastAPI function, public/ → CDN
examples/              # suites, firmware presets, station.json examples per backend
tests/                 # 33 tests: rollback E2E, SCPI/Modbus over TCP, flasher, auth, webhook, scheduler
Dockerfile, docker-compose.yml, .github/workflows/ci.yml, Makefile
```

## Design decisions worth talking about

- **Stdlib-only core.** Test stations are often locked-down and offline; the core
  runner has zero dependencies. FastAPI/YAML/DAQmx are optional extras.
- **Determinism over realism in CI.** Seeded noise means a red build is a real
  regression. On hardware, the same suite runs against live acquisition.
- **Rollback is verified, not assumed.** After rolling back, the full suite runs
  again; a failed verification is recorded as its own incident.
- **A failing build can never become the baseline.** `establish_baseline` refuses
  to bless a build that fails any case.
- **Noise measured in steady state.** Whole-capture std is dominated by the step
  transient; `steady_state_std` measures the actual noise floor.

## Roadmap

- [x] Trend charts across runs (SPC-style, with baseline bands)
- [x] Signed firmware bundles (HMAC-SHA256; asymmetric signatures next)
- [x] Cpk repeatability / process-capability analytics
- [x] SCPI + Modbus TCP drivers, flasher hook, API auth, webhooks, scheduled runs
- [ ] Validate backends on physical PXI/cDAQ, bench instrument and PLC hardware
- [ ] Parallel multi-DUT execution (one runner per station slot)
- [ ] TestStand sequence adapter + VeriStand channel mapping

## Acknowledgements

Dashboard design pass followed the [unslop](https://github.com/heydamir/unslop) method by Damir Sokolovsky (CC BY 4.0): audit the AI tells, set a direction, fix layer by layer.

## License

MIT
