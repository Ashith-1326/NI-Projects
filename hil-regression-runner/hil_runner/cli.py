"""Command-line interface.

Examples:
  hil-runner demo
  hil-runner baseline --suite examples/suites/motor_controller.json \
                      --firmware examples/firmware/v1.0.0.json
  hil-runner deploy   --suite examples/suites/motor_controller.json \
                      --firmware examples/firmware/v1.1.0-regressed.json
  hil-runner history
  hil-runner serve --port 8000
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core.deployment import DeploymentManager
from .core.loader import load_firmware, load_suite
from .core.report import html_report, junit_xml
from .core.runner import Runner
from .core.store import Store
from .hardware.simulator import SimulatedDAQ
from .paths import find_root

ROOT = find_root()


def _manager(args) -> tuple[DeploymentManager, Store]:
    store = Store(args.db)
    if getattr(args, "backend", "simulator") == "ni-daqmx":
        from .hardware.ni_daqmx import NIDAQmxDevice
        dut = NIDAQmxDevice()
    else:
        dut = SimulatedDAQ()
    return DeploymentManager(dut, store, args.state), store


def _print_run(run) -> None:
    print(f"\nRun {run.run_id} | suite={run.suite} firmware={run.firmware_version} "
          f"baseline={run.baseline_version or '-'} -> {run.status.value} "
          f"({run.passed} passed / {run.failed} failed)")
    for c in run.cases:
        mark = {"PASS": "✓", "WARN": "!", "FAIL": "✗", "CRITICAL": "✗✗"}[c.severity.value]
        print(f"  [{mark}] {c.case_id:<28} {c.severity.value}")
        for f in c.failures:
            print(f"        FAIL: {f}")
        for w in c.warnings:
            print(f"        warn: {w}")


def cmd_demo(args) -> int:
    """The 60-second story: good release -> regressed release -> auto-rollback."""
    manager, store = _manager(args)
    suite = load_suite(ROOT / "examples/suites/motor_controller.json")
    good = load_firmware(ROOT / "examples/firmware/v1.0.0.json")
    bad = load_firmware(ROOT / "examples/firmware/v1.1.0-regressed.json")
    fixed = load_firmware(ROOT / "examples/firmware/v1.1.1.json")

    print("=" * 72)
    print("STEP 1  Establish golden baseline with known-good firmware v1.0.0")
    _print_run(manager.establish_baseline(good, suite))

    print("\n" + "=" * 72)
    print("STEP 2  Deploy v1.1.0 (gain drift bug) — expect AUTO-ROLLBACK")
    outcome = manager.deploy(bad, suite)
    _print_run(outcome.run)
    print(f"\n>>> {outcome.action.upper()}: {outcome.reason}")
    print(f">>> Active firmware is now: {outcome.active_version}")
    if outcome.verification_run:
        print(">>> Post-rollback verification:")
        _print_run(outcome.verification_run)

    print("\n" + "=" * 72)
    print("STEP 3  Deploy fixed v1.1.1 — expect PROMOTION")
    outcome = manager.deploy(fixed, suite)
    _print_run(outcome.run)
    print(f"\n>>> {outcome.action.upper()}: active firmware = {outcome.active_version}")

    report_path = Path(args.report)
    report_path.write_text(html_report(outcome.run))
    print(f"\nHTML report written to {report_path}")
    print("Audit trail:")
    for row in reversed(store.audit_log(10)):
        print(f"  {row['event']:<28} {row['detail']}")
    return 0


def cmd_baseline(args) -> int:
    manager, _ = _manager(args)
    run = manager.establish_baseline(load_firmware(args.firmware), load_suite(args.suite))
    _print_run(run)
    return 0 if not run.failed else 1


def cmd_deploy(args) -> int:
    manager, _ = _manager(args)
    outcome = manager.deploy(load_firmware(args.firmware), load_suite(args.suite),
                             rollback_on_warn=args.strict)
    _print_run(outcome.run)
    print(f"\n>>> {outcome.action.upper()}: {outcome.reason}")
    print(f">>> Active firmware: {outcome.active_version}")
    if args.report:
        Path(args.report).write_text(html_report(outcome.run))
    if args.junit:
        Path(args.junit).write_text(junit_xml(outcome.run))
    return 0 if outcome.action == "promoted" else 2


def cmd_run(args) -> int:
    manager, store = _manager(args)
    suite = load_suite(args.suite)
    bundle = load_firmware(args.firmware)
    manager.dut.load_firmware(bundle)
    baseline = store.get_baseline(suite.name)
    run = Runner(manager.dut).run_suite(
        suite, baseline[1] if baseline else None, baseline[0] if baseline else None)
    store.save_run(run)
    _print_run(run)
    if args.report:
        Path(args.report).write_text(html_report(run))
    if args.junit:
        Path(args.junit).write_text(junit_xml(run))
    return 0 if not run.failed else 1


def cmd_history(args) -> int:
    store = Store(args.db)
    print(json.dumps({"runs": store.history(), "deployments": store.deployments()}, indent=2))
    return 0


def cmd_serve(args) -> int:
    try:
        import uvicorn
    except ImportError:
        print('Install the API extra first: pip install "hil-regression-runner[api]"', file=sys.stderr)
        return 1
    uvicorn.run("hil_runner.api:app", host=args.host, port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="hil-runner", description=__doc__)
    parser.add_argument("--db", default="hil_runner.db")
    parser.add_argument("--state", default="hil_state.json")
    parser.add_argument("--backend", choices=["simulator", "ni-daqmx"], default="simulator")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("demo", help="baseline -> regressed deploy -> auto-rollback -> fixed deploy")
    p.add_argument("--report", default="hil_report.html")
    p.set_defaults(fn=cmd_demo)

    for name, fn, help_text in [
        ("baseline", cmd_baseline, "establish golden baseline"),
        ("deploy", cmd_deploy, "deploy candidate with auto-rollback"),
        ("run", cmd_run, "run a suite once, no deployment"),
    ]:
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--suite", required=True)
        p.add_argument("--firmware", required=True)
        p.add_argument("--report")
        p.add_argument("--junit")
        if name == "deploy":
            p.add_argument("--strict", action="store_true", help="also roll back on warnings")
        p.set_defaults(fn=fn)

    sub.add_parser("history", help="show runs + deployments").set_defaults(fn=cmd_history)
    p = sub.add_parser("serve", help="start the REST API + dashboard")
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8000)
    p.set_defaults(fn=cmd_serve)

    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
