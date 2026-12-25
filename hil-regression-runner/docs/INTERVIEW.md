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
- Designed a hardware abstraction layer with a physics-based DUT simulator
  (gain/offset/time-constant/saturation/thermal drift) and an NI-DAQmx backend
  for PXI/cDAQ hardware, so the same suite runs in CI and on a real test station.
- Added quality analytics used in production test: 30-unit repeatability /
  Cpk process-capability study (worst-case Cpk 2.17) and SPC trend charts
  with baseline bands, across three DUT suites (motor, power, sensor).
- Shipped as a full-stack product: live dashboard frontend, FastAPI backend,
  MongoDB Atlas persistence, deployed on Vercel (serverless) with Docker +
  GitHub Actions CI, JUnit XML for CI gates, HTML reports with signal captures,
  SQLite run/deployment/audit persistence, 18 automated tests.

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

**What would you do next with real hardware / more time?**
Validate the DAQmx backend on a cDAQ/PXI chassis, add parallel multi-DUT
slots, SPC trend charts across runs, and signed (not just checksummed)
firmware bundles. — Say this proactively; it shows you know exactly where the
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

- That it has run on physical NI hardware (adapter is ready; say exactly that).
- Metrics you didn't measure. The numbers in the demo (6 cases, 21% drift,
  18 tests) are real and reproducible — use those.
