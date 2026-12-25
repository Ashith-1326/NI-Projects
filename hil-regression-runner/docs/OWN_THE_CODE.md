# Own The Code — your 7-day study plan

The project only scores 10/10 if **you** can defend it. This plan turns it
from "a project I have" into "a system I understand." ~45 min/day.
Rule: every day, explain the topic out loud in 2 minutes, as if to an
interviewer. If you stumble, that's tomorrow's first task.

## Day 1 — The story
- Run `python -m hil_runner.cli demo`. Narrate each step.
- Read `README.md` + `docs/INTERVIEW.md`. Memorize the 30-second pitch.
- **Checkpoint:** explain golden baseline vs last-known-good. (They differ:
  baseline = metric reference; LKG = firmware you roll back to.)

## Day 2 — Signal metrics
- Read `hil_runner/core/metrics.py`. Hand-compute steady-state, settling
  time and overshoot for a first-order step response.
- **Checkpoint:** why is noise measured as `steady_state_std` and not
  whole-capture `std`? (Transient dominates; you'd measure the step, not noise.)
- Exercise: change the settling band from 2% to 5% and predict the effect
  before running. Then run it.

## Day 3 — Regression detection
- Read `hil_runner/core/regression.py`.
- **Checkpoint:** a metric is in spec but drifted 4% vs baseline (budget 3%).
  Pass or fail? Why does that rule exist? What does WARN at 70% buy you?
- Exercise: add a new assertion to a suite JSON and watch it bite.

## Day 4 — Deployment & rollback
- Read `hil_runner/core/deployment.py` end to end.
- **Checkpoint:** draw the state machine on paper. What happens on power
  loss mid-deploy? Why is rollback *verified*? Why can a failing build
  never become the baseline?
- Exercise: break something on purpose (e.g. remove the verification run),
  run the tests, see which one catches you. Restore.

## Day 5 — Hardware abstraction
- Read `hil_runner/hardware/` (base, simulator, ni_daqmx).
- **Checkpoint:** what exactly changes when moving to a real cDAQ? (Only the
  HAL backend: AO stimulus + AI acquisition. Runner/detector/rollback: zero.)
- Know the simulator model cold: gain, offset, τ, saturation, drift, noise.

## Day 6 — Quality analytics (your differentiator)
- Read `hil_runner/core/analytics.py`. Learn Cpk properly:
  `Cpk = min((USL−μ)/3σ, (μ−LSL)/3σ)`, capable ≥ 1.33, excellent ≥ 1.67.
- **Checkpoint:** why does the study vary gain/offset/τ per unit instead of
  only noise? (Unit-to-unit population spread limits Cpk in production.)
- Explain the SPC trend chart and the ±3% baseline band.

## Day 7 — Full-stack + mock interview
- Trace one click: dashboard → `POST /api/deploy` → manager → HAL → metrics
  → detector → MongoDB → verdict. Name every file it touches.
- Run the demo, the Cpk study, and a custom-slider regression. Time yourself.
- Answer every question in `docs/INTERVIEW.md` out loud, no notes.

## Quiz (answers upside-down in your head — no peeking at code first)
1. Why deterministic seeds? What breaks if seeds differ per firmware?
2. Checksum vs HMAC signature — what does each protect against?
3. Why is the core stdlib-only? When would that be the wrong call?
4. A build passes all absolute limits but rolls back. How?
5. Cpk = 0.9. Ship or not? What do you investigate first?
6. Where does state live on Vercel, and why not in a file?
7. What would you validate first on real NI hardware?

If you can answer all seven crisply, the project is yours — and it will
sound like it in the room.
