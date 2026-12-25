# Interview & Resume Guide — HIL Regression Runner

## Resume bullets (pick 2–3, keep them honest)

- Built a Hardware-in-the-Loop regression runner (Python) that gates firmware
  deployments: candidate builds must pass a 6-case stimulus/response suite
  (step, sine, DC; steady-state, settling time, noise-floor metrics) or are
  **automatically rolled back** to the last-known-good build with a
  post-rollback verification run and full audit trail.
- Implemented dual regression detection — absolute spec limits plus
  golden-baseline drift thresholds — with deterministic seeded stimulus so
  failures are reproducible and never caused by measurement noise.
- Designed a hardware abstraction layer with four backends behind one
  interface — physics simulator (CI), NI-DAQmx (PXI/cDAQ), SCPI-over-TCP
  bench instruments (Keysight/Tektronix/Rigol, port 5025) and Modbus TCP
  PLCs (Emerson/industrial, port 502) — with the protocol drivers written
  on stdlib sockets (MBAP framing, FC03/04/06/16, exception decoding;
  SCPI error-queue checks and reconnect) and CI-tested end-to-end over
  real TCP against simulated instruments implementing the wire protocols.
- Built the real deployment path around the gate: external flasher hook
  (OpenOCD/STM32CubeProgrammer/J-Link command template; a failed flash
  blocks promotion and triggers rollback), API-key auth on mutating
  endpoints, Slack/Teams webhook alerts on rollback/promotion, and
  scheduled regression runs that catch station drift between deploys —
  all selected per station via station.json / environment.
- Added quality analytics used in production test: 30-unit repeatability /
  Cpk process-capability study (worst-case Cpk 2.17) and SPC trend charts
  with baseline bands, across three DUT suites (motor, power, sensor).
- Shipped as a full-stack product: live dashboard frontend, FastAPI backend,
  MongoDB Atlas persistence, deployed on Vercel (serverless) with Docker +
  GitHub Actions CI, JUnit XML for CI gates, HTML reports with signal captures,
  SQLite run/deployment/audit persistence, 33 automated tests.

## 30-second pitch

"Test stations catch failures, but a build can drift for weeks while still
being 'in spec' — until it isn't. My system treats every firmware deploy as a
gated release: flash the candidate, run the HIL suite, compare every metric
against both spec limits and a golden baseline, and if anything regresses,
automatically roll back to the last-known-good build and re-verify. It runs
against a physics simulator in CI and has an NI-DAQmx backend for real
PXI/cDAQ hardware, with the same runner code in both cases."

## Questions they will ask — and strong answers

**Why a simulator instead of only real hardware?**
Hardware is scarce, expensive, and non-deterministic. The simulator makes the
deploy→test→rollback loop runnable in CI on every commit with reproducible
results; the HAL means the identical suite then runs on the station. This is
the same reason NI VeriStand supports model-in-the-loop before HIL.

**How do you distinguish a regression from noise?**
Three layers: deterministic seeds (identical firmware ⇒ identical capture),
steady-state metric windows (noise floor measured after settling, not during
the transient), and drift budgets with a WARN band at 70% so slow drift is
visible before it becomes a failure.

**What if the rollback itself fails?**
The rollback is verified by re-running the full suite. A failed verification
is recorded in the audit log as a distinct incident, and the last-known-good
pointer is only ever moved on a fully green run — it's persisted atomically
so power loss can't corrupt it.

**How would this fit NI TestStand / VeriStand?**
The CLI exit code (0 promoted / 2 rolled back) and JUnit XML drop into a
TestStand sequence step today. The HAL is the seam where VeriStand channel
mapping or a PXI module driver would replace the simulator/DAQmx backend
without touching the runner, regression, or rollback logic.

**What are the safety considerations?**
Over-temperature and over-output interlocks abort a run immediately and count
as critical (triggering rollback). Firmware bundles are SHA-256 sealed and
verified before flashing; a failing build can never be blessed as the golden
baseline.

**Is this just a demo? How would it run on our station?**
The simulator is one of four backends. On a station PC you copy a
station.json (examples for NI-DAQmx, SCPI bench, Modbus PLC are in the
repo), point it at the instrument IP / DAQ channels, set the flasher
command for your vendor tool, and the identical gate runs against real
hardware — dashboard shows backend, connection status and instrument
identity live. The SCPI/Modbus drivers are tested over real TCP against
simulated instruments that implement the actual protocols, so framing,
error queues and exception paths are proven; what remains per site is
validating against your specific instrument dialect and wiring.

**Why write Modbus/SCPI drivers instead of using a library?**
Station PCs are often locked-down and offline; stdlib sockets mean zero
install friction and no VISA runtime. The protocols are small — MBAP
framing plus four function codes, line-based SCPI — and writing them
means I understand exactly what is on the wire when something fails at
2 a.m. on a line.

**What happens when the flasher itself fails?**
Same as a regression: promotion is blocked, last-known-good is re-flashed,
the suite re-runs to verify, and the incident (with flasher output) is in
the audit log and fired to the webhook. A build that cannot flash can
never become last-known-good.

**What would you do next with real hardware / more time?**
Validate each backend on physical hardware (cDAQ/PXI chassis, a Keysight
supply, a PLC), add parallel multi-DUT slots, and asymmetric firmware
signatures. — Say this proactively; it shows you know exactly where the
boundary of the current work is.

## Demo script (2 minutes, live)

1. `python -m hil_runner.cli demo` — narrate the three steps as they print.
2. Point at the regression line: *"21% steady-state drift vs a 3% budget —
   caught, rolled back, verified, all automatic."*
3. Open `hil_report.html` — signal sparklines per case.
4. `docker compose up` → dashboard at localhost:8000, `POST /deploy` the bad
   build from `/docs` and watch it roll back via API.
5. Show `tests/` — *"the rollback path itself is under test, including
   checksum tampering and the over-temperature interlock."*

## Do NOT claim

- That it has run on physical NI/SCPI/Modbus hardware. Say exactly this:
  "Protocol drivers are tested end-to-end over TCP against simulated
  instruments implementing the real wire protocols; physical validation
  is per-site."
- Metrics you didn't measure. The numbers in the demo (6 cases, 21% drift,
  33 tests) are real and reproducible — use those.
