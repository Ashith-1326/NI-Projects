# Benchmarks

Measured with `python scripts/benchmark.py` (stdlib only, simulator backend,
median of 20 runs unless noted). Re-run it — these numbers are reproducible,
not marketing.

| Operation | Median | p95 |
|---|---:|---:|
| Full 6-case HIL suite | 4.5 ms | 4.7 ms |
| Baseline + regressed deploy + auto-rollback + verification | 14.5 ms | 15.8 ms |
| 30-unit Cpk repeatability study (5 runs) | 137.5 ms | 137.9 ms |

Why it matters: the entire deploy gate — including catching a regression,
rolling back and re-verifying — completes in ~15 ms of compute. On real
hardware the budget is dominated by acquisition time (the suite captures
~3.3 s of signal), so the gate adds no meaningful latency to a station cycle.
That is what makes "run it on every build" realistic instead of aspirational.
