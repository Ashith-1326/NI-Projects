# Contributing

```bash
pip install -e ".[api,dev]"
python -m pytest          # all tests must pass
ruff check hil_runner tests api scripts
python -m hil_runner.cli demo
docker compose up --build # full stack + MongoDB
```

Principles:
- **Core stays stdlib-only.** FastAPI / PyYAML / pymongo / nidaqmx are optional extras.
- **Determinism is a feature.** Identical firmware must reproduce identical captures.
- **Rollback is verified, never assumed.** Don't weaken that path.
- New metrics/suites/backends need tests; new claims in docs need a command that reproduces them.
