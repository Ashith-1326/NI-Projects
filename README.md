# NI Projects

Test & measurement engineering projects by **Ashith**, built for the NI / Emerson
internship — each one deployable, tested, and documented like production work.

| # | Project | What it does | Stack |
|---|---|---|---|
| 1 | [HIL Regression Runner with Auto-Rollback](hil-regression-runner/) · [▶ Live demo](https://hil-regression-runner.onrender.com/?demo=1) | Hardware-in-the-Loop regression gate: deploys firmware to a DUT, runs 16 HIL cases across 3 suites, detects regressions vs a golden baseline, and automatically rolls back to the last-known-good build. Cpk analytics, SPC trends, signed firmware. | Python · FastAPI · MongoDB · Docker · CI |
| 2–5 | Coming soon | | |

Start with Project 1's [README](hil-regression-runner/README.md) — or run the
60-second demo: `cd hil-regression-runner && python -m hil_runner.cli demo`
