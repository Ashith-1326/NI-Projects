"""HIL Station Console backend — station PC, Docker and Vercel from one codebase.

Database selection (first match wins):
  MONGODB_URI set   -> MongoDB Atlas (persistent, production)
  HIL_DB set        -> SQLite file (local station)
  neither           -> in-memory store (ephemeral; seeded sample history)

Station selection: station.json / HIL_BACKEND chooses the DUT backend
(simulator | ni-daqmx | scpi | modbus) plus flasher hook, webhook alerts
and scheduled runs — see hil_runner/station.py and docs/REAL_WORLD.md.
Mutating endpoints require X-API-Key when HIL_API_KEY is set.

Frontend: public/ is served by Vercel's CDN in production and by this app
locally, so `hil-runner serve` gives the full product on one port.
"""
from __future__ import annotations

import hmac
import os
import time
import uuid

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from .core.analytics import repeatability_study, trend_series
from .core.deployment import DeploymentManager
from .core.loader import load_firmware, load_suite
from .core.models import FirmwareBundle
from .core.runner import Runner
from .paths import find_root
from .registry import (
    bundle_of,
    compute_stats,
    make_build,
    seed_station_history,
    sync_build_statuses,
)
from .station import build_dut, build_flasher, build_notifier, load_station_config, station_status

ROOT = find_root()
SUITE_PATH = os.environ.get("HIL_SUITE", str(ROOT / "examples/suites/motor_controller.json"))
SUITES = {
    "motor_controller": ROOT / "examples/suites/motor_controller.json",
    "power_supply": ROOT / "examples/suites/power_supply.json",
    "sensor_frontend": ROOT / "examples/suites/sensor_frontend.json",
}


def _suite(name: str | None):
    if name is None:
        return load_suite(SUITE_PATH)
    if name not in SUITES:
        raise HTTPException(404, f"unknown suite {name}; choose from {sorted(SUITES)}")
    return load_suite(SUITES[name])
PRESETS = {
    "v1.0.0": ROOT / "examples/firmware/v1.0.0.json",
    "v1.1.0": ROOT / "examples/firmware/v1.1.0-regressed.json",
    "v1.1.1": ROOT / "examples/firmware/v1.1.1.json",
}


def _make_store():
    uri = os.environ.get("MONGODB_URI", "").strip()
    if uri:
        from .core.mongo_store import MongoStore
        return MongoStore(uri, os.environ.get("MONGODB_DB", "hil_runner"))
    if os.environ.get("HIL_DB"):
        from .core.store import Store
        return Store(os.environ["HIL_DB"])
    from .core.mongo_store import MemoryStore
    return MemoryStore()


store = _make_store()
station_config = load_station_config()
dut = build_dut(station_config)
manager = DeploymentManager(
    dut, store,  # state in DB: serverless-safe
    flasher=build_flasher(station_config),
    notifier=build_notifier(station_config, audit=store.audit),
)

# Sample operational history on a fresh simulator station (HIL_SEED=0 to
# disable; never on hardware backends, never over existing data).
if station_config["backend"] == "simulator":
    seed_station_history(store, dut, {k: load_suite(v) for k, v in SUITES.items()})

# Scheduled regression runs against active firmware (station PCs; off by
# default, HIL_SCHEDULE_MINUTES to enable).
scheduler = None
if station_config.get("schedule_minutes"):
    from .core.scheduler import ScheduledRunner
    scheduler = ScheduledRunner(
        manager, lambda: load_suite(SUITE_PATH),
        interval_s=float(station_config["schedule_minutes"]) * 60,
        notifier=manager.notifier,
    ).start()

app = FastAPI(title="HIL Station Console", version=__version__,
              docs_url="/api/docs", openapi_url="/api/openapi.json",
              description="Hardware-in-the-Loop regression gate with automatic rollback.")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"],
                   allow_headers=["*"])


@app.middleware("http")
async def security_and_tracing(request: Request, call_next):
    """Security headers + request ID + timing on every response."""
    request_id = uuid.uuid4().hex[:12]
    start = time.monotonic()
    response = await call_next(request)
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Response-Time-Ms"] = f"{(time.monotonic() - start) * 1000:.1f}"
    return response


SIGNING_KEY = os.environ.get("HIL_SIGNING_KEY") or None
API_KEY = os.environ.get("HIL_API_KEY") or None


def require_api_key(request: Request) -> None:
    """Mutating endpoints require X-API-Key when HIL_API_KEY is configured."""
    if API_KEY is None:
        return
    supplied = request.headers.get("x-api-key", "")
    if not hmac.compare_digest(supplied, API_KEY):
        raise HTTPException(401, "missing or invalid X-API-Key header")


AUTH = [Depends(require_api_key)]


def _seal(bundle: FirmwareBundle) -> FirmwareBundle:
    return bundle.sign(SIGNING_KEY) if SIGNING_KEY else bundle.seal()


class DeployRequest(BaseModel):
    version: str = Field(min_length=1, max_length=40)
    params: dict[str, float] = {}
    notes: str = ""
    suite: str | None = None
    triggered_by: str = "console"


class BuildRegisterRequest(BaseModel):
    version: str = Field(min_length=1, max_length=40)
    commit_sha: str = ""
    branch: str = ""
    author: str = ""
    notes: str = ""
    params: dict[str, float] = {}
    bundle: dict | None = None  # alternatively paste a full bundle JSON


class GateDeployRequest(BaseModel):
    suite: str | None = None
    triggered_by: str = "console"
    establish_baseline: bool = False


def _state() -> dict:
    lkg = manager.last_known_good()
    baseline = store.get_baseline(load_suite(SUITE_PATH).name)
    return {
        "active_firmware": dut.current_version(),
        "last_known_good": lkg.version if lkg else None,
        "baseline_version": baseline[0] if baseline else None,
        "database": getattr(store, "backend", "unknown"),
        "dut": dut.health(),
        "station": station_status(station_config, dut,
                                  auth_required=API_KEY is not None),
        "runs": len(store.history(500)),
        "deployments": len(store.deployments(500)),
        "builds": len(store.list_builds()),
        "active_build": store.get_build(dut.current_version()),
    }


def _outcome(outcome) -> dict:
    return {
        "action": outcome.action,
        "candidate_version": outcome.candidate_version,
        "active_version": outcome.active_version,
        "reason": outcome.reason,
        "run": outcome.run.to_dict(),
        "verification_run": outcome.verification_run.to_dict()
        if outcome.verification_run else None,
        "state": _state(),
    }



def _triggered_by(request: Request, fallback: str = "console") -> str:
    return request.headers.get("x-triggered-by") or fallback


def _ensure_build(bundle: FirmwareBundle, author: str = "") -> dict:
    build = store.get_build(bundle.version)
    if build is None:
        build = make_build(bundle, author=author)
        store.save_build(build)
        store.audit("build:registered",
                    f"{bundle.version} registered"
                    + (f" by {author}" if author else ""))
    return build


def _sync(outcome_action: str, candidate: str, run_id: str | None = None) -> None:
    lkg = manager.last_known_good()
    sync_build_statuses(
        store, active=dut.current_version(),
        last_known_good=lkg.version if lkg else None,
        outcome_action=outcome_action, candidate=candidate, run_id=run_id)


@app.get("/api/builds")
def list_builds() -> list[dict]:
    return store.list_builds()


@app.post("/api/builds", dependencies=AUTH, status_code=201)
def register_build(req: BuildRegisterRequest, request: Request) -> dict:
    """Register a firmware artifact in the builds registry (candidate)."""
    if req.bundle:
        bundle = FirmwareBundle.from_dict(
            {"version": req.version, **req.bundle} if "version" not in req.bundle
            else req.bundle)
        if req.params:
            bundle.params = req.params
        if req.notes:
            bundle.notes = req.notes
    else:
        bundle = FirmwareBundle(req.version, req.params, req.notes)
    bundle = _seal(bundle)
    if store.get_build(bundle.version) is not None:
        raise HTTPException(409, f"build {bundle.version} is already registered")
    build = make_build(bundle, commit_sha=req.commit_sha, branch=req.branch,
                       author=req.author or _triggered_by(request))
    store.save_build(build)
    store.audit("build:registered",
                f"{bundle.version} registered by {build['author'] or 'console'}"
                + (f" ({req.branch}@{req.commit_sha})" if req.commit_sha else ""))
    return build


@app.get("/api/builds/{version}")
def get_build(version: str) -> dict:
    build = store.get_build(version)
    if build is None:
        raise HTTPException(404, f"build {version} is not registered")
    return build


@app.post("/api/builds/{version}/deploy", dependencies=AUTH)
def deploy_build(version: str, req: GateDeployRequest, request: Request) -> dict:
    """Run the regression gate for a registered build.

    Flash hook -> suite vs golden baseline -> promote to last-known-good,
    or auto-rollback + verification. The first build on an empty station
    establishes the golden baseline."""
    build = store.get_build(version)
    if build is None:
        raise HTTPException(404, f"build {version} is not registered")
    bundle = _seal(bundle_of(build))
    suite_obj = _suite(req.suite)
    triggered_by = _triggered_by(request, req.triggered_by)
    no_baseline = store.get_baseline(suite_obj.name) is None
    try:
        if req.establish_baseline or no_baseline:
            run = manager.establish_baseline(bundle, suite_obj,
                                             triggered_by=triggered_by)
            _sync("baseline_established", version, run.run_id)
            return {"action": "baseline_established", "candidate_version": version,
                    "active_version": version, "reason": "golden baseline established",
                    "run": run.to_dict(), "verification_run": None, "state": _state()}
        outcome = manager.deploy(bundle, suite_obj, triggered_by=triggered_by)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc
    _sync(outcome.action, version, outcome.run.run_id)
    return _outcome(outcome)


@app.post("/api/gate/rerun", dependencies=AUTH)
def rerun_gate(req: GateDeployRequest, request: Request) -> dict:
    """Re-run the regression gate against the active build (drift watch)."""
    suite_obj = _suite(req.suite)
    baseline = store.get_baseline(suite_obj.name)
    if baseline is None or dut.current_version() == "unprovisioned":
        raise HTTPException(409, "no active build / golden baseline on this station")
    run = Runner(dut).run_suite(suite_obj, baseline[1], baseline[0])
    store.save_run(run)
    store.audit("gate:rerun",
                f"{dut.current_version()} re-ran {suite_obj.name}: "
                f"{run.passed} passed, {run.failed} failed (run {run.run_id})")
    return {"action": "gate_rerun", "active_version": dut.current_version(),
            "run": run.to_dict(), "state": _state()}


@app.get("/api/stats")
def stats() -> dict:
    lkg = manager.last_known_good()
    return compute_stats(store, active_version=dut.current_version(),
                         last_known_good=lkg.version if lkg else None)


@app.get("/api/station")
def station() -> dict:
    return {
        "station": station_status(station_config, dut,
                                  auth_required=API_KEY is not None),
        "database": getattr(store, "backend", "unknown"),
        "suites": suites(),
        "gate_policy": {
            "dual_detection": "absolute spec limits + % drift vs golden baseline",
            "warn_band": "WARN at 70% of the drift budget, before failure",
            "rollback": "automatic on FAIL/CRITICAL or flash failure, then re-verified",
            "signed_bundles": "HMAC-SHA256 required" if SIGNING_KEY
            else "SHA-256 sealed (set HIL_SIGNING_KEY to require HMAC)",
            "safety_interlocks": "over-temperature / over-output abort as CRITICAL",
        },
        "sample_history": station_config["backend"] == "simulator"
        and os.environ.get("HIL_SEED", "1") != "0",
    }


@app.get("/api/health")
def health() -> dict:
    state = _state()
    connection = state["station"]["connection"]
    status = "ok" if connection in ("connected", "simulated") else "degraded"
    return {"status": status, "version": __version__, **state}


@app.get("/api/state")
def state() -> dict:
    return _state()


@app.get("/api/suites")
def suites() -> list[dict]:
    out = []
    for key, path in SUITES.items():
        s = load_suite(path)
        baseline = store.get_baseline(s.name)
        out.append({"id": key, "name": s.name, "description": s.description,
                    "cases": len(s.cases),
                    "baseline_version": baseline[0] if baseline else None})
    return out


@app.get("/api/suite")
def suite(name: str | None = None) -> dict:
    s = _suite(name)
    return {"name": s.name, "description": s.description,
            "cases": [{"id": c.id, "name": c.name, "stimulus": c.stimulus,
                       "amplitude": c.amplitude, "tags": c.tags} for c in s.cases]}


@app.get("/api/presets")
def presets() -> dict:
    return {v: load_firmware(p).to_dict() for v, p in PRESETS.items()}


@app.post("/api/baseline", dependencies=AUTH)
def baseline(req: DeployRequest) -> dict:
    bundle = _seal(FirmwareBundle(req.version, req.params, req.notes))
    _ensure_build(bundle, req.triggered_by)
    try:
        run = manager.establish_baseline(bundle, _suite(req.suite),
                                         triggered_by=req.triggered_by)
    except RuntimeError as exc:
        raise HTTPException(422, str(exc)) from exc
    _sync("baseline_established", req.version, run.run_id)
    return {"run": run.to_dict(), "state": _state()}


@app.post("/api/deploy", dependencies=AUTH)
def deploy(req: DeployRequest) -> dict:
    """Deploy a candidate build; auto-rolls back on any regression."""
    bundle = _seal(FirmwareBundle(req.version, req.params, req.notes))
    _ensure_build(bundle, req.triggered_by)
    try:
        outcome = manager.deploy(bundle, _suite(req.suite),
                                 triggered_by=req.triggered_by)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    _sync(outcome.action, req.version, outcome.run.run_id)
    return _outcome(outcome)


@app.post("/api/deploy-preset/{version}", dependencies=AUTH)
def deploy_preset(version: str, suite: str | None = None) -> dict:
    if version not in PRESETS:
        raise HTTPException(404, f"unknown preset {version}")
    bundle = _seal(load_firmware(PRESETS[version]))  # trusted server-side presets
    suite_obj = _suite(suite)
    if version == "v1.0.0":
        _ensure_build(bundle)
        run = manager.establish_baseline(bundle, suite_obj)
        _sync("baseline_established", version, run.run_id)
        return {"action": "baseline_established", "active_version": version,
                "run": run.to_dict(), "verification_run": None, "state": _state()}
    _ensure_build(bundle)
    try:
        outcome = manager.deploy(bundle, suite_obj)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    _sync(outcome.action, version, outcome.run.run_id)
    return _outcome(outcome)


@app.post("/api/demo", dependencies=AUTH)
def demo() -> dict:
    """The full story in one call: baseline -> regressed -> rollback -> fixed."""
    store.reset()
    suite_obj = load_suite(SUITE_PATH)
    steps = []
    _ensure_build(load_firmware(PRESETS["v1.0.0"]))
    run = manager.establish_baseline(load_firmware(PRESETS["v1.0.0"]), suite_obj)
    _sync("baseline_established", "v1.0.0", run.run_id)
    steps.append({"step": "baseline", "action": "baseline_established",
                  "active_version": "v1.0.0", "run": run.to_dict()})
    for version in ("v1.1.0", "v1.1.1"):
        _ensure_build(load_firmware(PRESETS[version]))
        outcome = manager.deploy(load_firmware(PRESETS[version]), suite_obj)
        _sync(outcome.action, version, outcome.run.run_id)
        steps.append({"step": f"deploy_{version}", **_outcome(outcome)})
    return {"steps": steps, "state": _state(),
            "audit": store.audit_log(20), "history": store.history(20)}


@app.post("/api/rollback", dependencies=AUTH)
def rollback() -> dict:
    try:
        outcome = manager.manual_rollback(load_suite(SUITE_PATH),
                                          triggered_by="console")
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    _sync("manual_rollback", outcome.active_version, outcome.run.run_id)
    return _outcome(outcome)


@app.post("/api/reset", dependencies=AUTH)
def reset() -> dict:
    store.reset()
    return {"status": "reset", "state": _state()}


class RepeatabilityRequest(BaseModel):
    repetitions: int = Field(default=30, ge=5, le=200)
    suite: str | None = None


@app.post("/api/repeatability", dependencies=AUTH)
def repeatability(req: RepeatabilityRequest) -> dict:
    """Cpk process-capability study on the active firmware."""
    if dut.current_version() == "unprovisioned":
        raise HTTPException(409, "deploy a build first, then run the study")
    return repeatability_study(Runner(dut), _suite(req.suite), req.repetitions)


@app.get("/api/trends")
def trends(case_id: str | None = None, metric: str = "steady_state",
           suite: str | None = None) -> dict:
    """SPC trend of one metric across stored runs, with control limits."""
    suite_obj = _suite(suite)
    case_id = case_id or suite_obj.cases[0].id
    baseline = store.get_baseline(suite_obj.name)
    baseline_value = baseline[1].get(case_id, {}).get(metric) if baseline else None
    runs = [r for r in store.all_runs(100) if r["suite"] == suite_obj.name]
    return trend_series(runs, case_id, metric, baseline_value)


@app.get("/api/runs")
def runs(limit: int = 20) -> list[dict]:
    return store.history(limit)


@app.get("/api/runs/{run_id}")
def get_run(run_id: str) -> dict:
    run = store.get_run(run_id)
    if run is None:
        raise HTTPException(404, "run not found")
    return run


@app.get("/api/deployments")
def deployments() -> list[dict]:
    return store.deployments()


@app.get("/api/audit")
def audit() -> list[dict]:
    return store.audit_log()


# Local/Docker: serve the frontend from the same process.
# On Vercel, public/ is served by the CDN and only /api/* reaches this app.
_public = ROOT / "public"
if _public.exists() and not os.environ.get("VERCEL"):
    app.mount("/", StaticFiles(directory=_public, html=True), name="frontend")
