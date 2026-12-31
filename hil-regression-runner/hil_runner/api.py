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
import math
import os
import re
import threading
import time
import uuid
from collections import defaultdict, deque

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator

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
# Same-origin by default: the console is served by this app (or the same
# Vercel origin). Cross-origin API consumers must be allowlisted explicitly
# via HIL_CORS_ORIGINS="https://example.com,https://other.example" — never
# wildcard, so random websites cannot drive mutating endpoints from a
# visitor's browser. No credentials are used, so allow_credentials stays off.
_cors_origins = [o.strip() for o in os.environ.get("HIL_CORS_ORIGINS", "").split(",")
                 if o.strip()]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware, allow_origins=_cors_origins, allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-API-Key", "X-Triggered-By"],
        max_age=600)

# --- In-memory rate limiting (per instance; proportionate for a single
# free-tier station — see SECURITY.md for the honest limit) -----------------
_RATE_WINDOW_S = 60.0
_MUTATION_LIMIT = 30        # POST /api/* per IP per minute
_EXPENSIVE_LIMIT = 10       # gate runs / demo / reset / rollback / Cpk
_AUTH_FAIL_LIMIT = 10       # failed X-API-Key attempts per IP per minute
_MAX_BODY_BYTES = 64 * 1024
_EXPENSIVE_RE = re.compile(
    r"^/api/(demo|reset|rollback|baseline|deploy|deploy-preset/|"
    r"repeatability|gate/rerun)|/deploy$")
_rate_lock = threading.Lock()
_rate_hits: dict[str, deque] = defaultdict(deque)


def _rate_check(key: str, limit: int) -> int | None:
    """Record a hit; return Retry-After seconds if over the limit."""
    now = time.monotonic()
    with _rate_lock:
        hits = _rate_hits[key]
        while hits and hits[0] <= now - _RATE_WINDOW_S:
            hits.popleft()
        if len(hits) >= limit:
            return max(1, int(_RATE_WINDOW_S - (now - hits[0])) + 1)
        hits.append(now)
        return None


def _rate_peek(key: str, limit: int) -> int | None:
    now = time.monotonic()
    with _rate_lock:
        hits = _rate_hits[key]
        while hits and hits[0] <= now - _RATE_WINDOW_S:
            hits.popleft()
        if len(hits) >= limit:
            return max(1, int(_RATE_WINDOW_S - (now - hits[0])) + 1)
        return None


def _client_ip(request: Request) -> str:
    # Behind Render/Vercel the socket peer is the platform proxy; the first
    # X-Forwarded-For hop is the visitor. It is spoofable on a direct
    # deployment, which only weakens rate limiting — never auth.
    forwarded = request.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if forwarded and len(forwarded) <= 64:
        return forwarded
    return request.client.host if request.client else "unknown"


_CSP = ("default-src 'self'; script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
        "connect-src 'self'; font-src 'self'; manifest-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; "
        "frame-ancestors 'none'")
# Swagger UI (/api/docs) loads its JS/CSS from jsDelivr and uses inline
# bootstrapping; it gets a scoped, still-restrictive policy instead of
# weakening the console's CSP.
_CSP_DOCS = ("default-src 'self'; "
             "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
             "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
             "img-src 'self' data: https://fastapi.tiangolo.com; "
             "connect-src 'self'; object-src 'none'; base-uri 'self'; "
             "frame-ancestors 'none'")


def _apply_security_headers(request: Request, response, request_id: str,
                            start: float) -> None:
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = (
        "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
    response.headers["Content-Security-Policy"] = (
        _CSP_DOCS if request.url.path.startswith("/api/docs") else _CSP)
    # HSTS only over HTTPS (Render/Vercel terminate TLS and set
    # X-Forwarded-Proto); sending it on plain-HTTP local stations is wrong.
    if (request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").split(",")[0].strip()
            == "https"):
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains")
    response.headers["X-Response-Time-Ms"] = f"{(time.monotonic() - start) * 1000:.1f}"


@app.middleware("http")
async def security_and_tracing(request: Request, call_next):
    """Rate limits + body cap + security headers + request ID on every response."""
    request_id = uuid.uuid4().hex[:12]
    start = time.monotonic()
    if request.method == "POST" and request.url.path.startswith("/api/"):
        ip = _client_ip(request)
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > _MAX_BODY_BYTES:
            response = JSONResponse({"detail": "request body too large"},
                                    status_code=413)
            _apply_security_headers(request, response, request_id, start)
            return response
        retry = _rate_peek(f"authfail:{ip}", _AUTH_FAIL_LIMIT)
        if retry is None:
            expensive = bool(_EXPENSIVE_RE.search(request.url.path))
            retry = _rate_check(
                f"{'expensive' if expensive else 'mutation'}:{ip}",
                _EXPENSIVE_LIMIT if expensive else _MUTATION_LIMIT)
        if retry is not None:
            response = JSONResponse(
                {"detail": "rate limit exceeded; slow down and retry"},
                status_code=429, headers={"Retry-After": str(retry)})
            _apply_security_headers(request, response, request_id, start)
            return response
        response = await call_next(request)
        if response.status_code == 401:
            _rate_check(f"authfail:{ip}", _AUTH_FAIL_LIMIT)
    else:
        response = await call_next(request)
    _apply_security_headers(request, response, request_id, start)
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    """422 without echoing submitted input back (also keeps NaN/Infinity
    payloads from breaking JSON serialization of the error itself)."""
    detail = [{"loc": [str(part) for part in err["loc"]],
               "msg": err["msg"], "type": err["type"]}
              for err in exc.errors()]
    response = JSONResponse({"detail": detail}, status_code=422)
    _apply_security_headers(request, response, uuid.uuid4().hex[:12],
                            time.monotonic())
    return response


@app.exception_handler(Exception)
async def unhandled_error(request: Request, exc: Exception):
    """No stack traces or internals in error responses (debug stays off)."""
    response = JSONResponse({"detail": "internal server error"}, status_code=500)
    _apply_security_headers(request, response, uuid.uuid4().hex[:12],
                            time.monotonic())
    return response


SIGNING_KEY = os.environ.get("HIL_SIGNING_KEY") or None
API_KEY = os.environ.get("HIL_API_KEY") or None


# Fail closed on real hardware: a station driving an actual instrument (or
# with an external flasher configured) must not accept unauthenticated
# mutations just because the operator forgot HIL_API_KEY. The intentionally
# public simulator demo stays open so recruiters can run the gate.
_MUTATIONS_LOCKED = (station_config["backend"] != "simulator"
                     or bool((station_config.get("flasher") or {}).get("command")))


def require_api_key(request: Request) -> None:
    """Mutating endpoints require X-API-Key when HIL_API_KEY is configured."""
    if API_KEY is None:
        if _MUTATIONS_LOCKED:
            raise HTTPException(
                503, "station is on real hardware/flasher but HIL_API_KEY is "
                     "not set; refusing unauthenticated changes")
        return
    supplied = request.headers.get("x-api-key", "")
    if not hmac.compare_digest(supplied.encode(), API_KEY.encode()):
        raise HTTPException(401, "missing or invalid X-API-Key header")


AUTH = [Depends(require_api_key)]


def _seal_trusted(bundle: FirmwareBundle) -> FirmwareBundle:
    """Sign/seal a bundle that came from trusted server-side files only
    (presets/demo). Never use this on user-supplied input: server-signing
    arbitrary submissions would make HIL_SIGNING_KEY meaningless."""
    return bundle.sign(SIGNING_KEY) if SIGNING_KEY else bundle.seal()


def _prepare_user_bundle(bundle: FirmwareBundle, *, presigned: bool) -> FirmwareBundle:
    """Validate a user-supplied bundle.

    With HIL_SIGNING_KEY set, only a bundle pre-signed by the release
    process (valid HMAC over its checksum) is accepted — the server does
    not sign on the submitter's behalf. Without a signing key (public
    demo), the bundle is simply SHA-256 sealed."""
    if SIGNING_KEY:
        if not presigned or not bundle.verify_signature(SIGNING_KEY):
            raise HTTPException(
                403, "HIL_SIGNING_KEY is set: submit a pre-signed bundle JSON "
                     "(valid HMAC signature); the server does not sign "
                     "user-supplied bundles")
        return bundle
    return bundle.seal()


def _public_build(build: dict | None) -> dict | None:
    """Build record for API responses: never echo the HMAC signature."""
    if build is None:
        return None
    return {k: v for k, v in build.items() if k != "signature"}


# Version strings end up in flasher argv, temp filenames and SCPI commands,
# so they are restricted to a safe alphabet (no spaces, quotes, slashes or
# newlines — no argv/path/command injection through a version).
VERSION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._+\-]{0,39}$"
_PARAM_KEY = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,63}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _clean_text(value: str) -> str:
    return _CONTROL.sub("", value).strip()


def _validate_params(params: dict[str, float]) -> dict[str, float]:
    if len(params) > 32:
        raise ValueError("at most 32 bundle parameters")
    for key, value in params.items():
        if not _PARAM_KEY.match(key):
            raise ValueError(f"invalid parameter name {key!r}")
        if not math.isfinite(value) or abs(value) > 1e6:
            raise ValueError(f"parameter {key!r} must be finite and within ±1e6")
    return params


class BundleRequest(BaseModel):
    """A pasted firmware bundle JSON (strict: unknown fields rejected)."""
    model_config = ConfigDict(extra="forbid")

    version: str = Field(pattern=VERSION_PATTERN)
    params: dict[str, float] = {}
    notes: str = Field(default="", max_length=500)
    checksum: str = Field(default="", max_length=128)
    signature: str = Field(default="", max_length=128)

    _params_ok = field_validator("params")(_validate_params)
    _notes_ok = field_validator("notes")(_clean_text)


class DeployRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(pattern=VERSION_PATTERN)
    params: dict[str, float] = {}
    notes: str = Field(default="", max_length=500)
    suite: str | None = Field(default=None, max_length=40)
    triggered_by: str = Field(default="console", max_length=80)
    bundle: BundleRequest | None = None  # pre-signed bundle (signed stations)

    _params_ok = field_validator("params")(_validate_params)
    _text_ok = field_validator("notes", "triggered_by")(_clean_text)


class BuildRegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Field(pattern=VERSION_PATTERN)
    commit_sha: str = Field(default="", max_length=64,
                            pattern=r"^[0-9a-fA-F]{0,64}$")
    branch: str = Field(default="", max_length=120)
    author: str = Field(default="", max_length=80)
    notes: str = Field(default="", max_length=500)
    params: dict[str, float] = {}
    bundle: BundleRequest | None = None  # alternatively paste a full bundle JSON

    _params_ok = field_validator("params")(_validate_params)
    _text_ok = field_validator("branch", "author", "notes")(_clean_text)


class GateDeployRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suite: str | None = Field(default=None, max_length=40)
    triggered_by: str = Field(default="console", max_length=80)
    establish_baseline: bool = False

    _text_ok = field_validator("triggered_by")(_clean_text)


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
        "active_build": _public_build(store.get_build(dut.current_version())),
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
    supplied = _clean_text(request.headers.get("x-triggered-by", ""))[:80]
    return supplied or fallback


def _user_bundle(req) -> FirmwareBundle:
    """Bundle from a request: pasted bundle JSON is authoritative (form
    params/notes do not override it, which would invalidate a signature)."""
    if req.bundle is not None:
        bundle = FirmwareBundle(req.bundle.version, dict(req.bundle.params),
                                req.bundle.notes, checksum=req.bundle.checksum,
                                signature=req.bundle.signature)
        return _prepare_user_bundle(bundle, presigned=True)
    bundle = FirmwareBundle(req.version, dict(req.params), req.notes)
    return _prepare_user_bundle(bundle, presigned=False)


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
    return [_public_build(b) for b in store.list_builds()]


@app.post("/api/builds", dependencies=AUTH, status_code=201)
def register_build(req: BuildRegisterRequest, request: Request) -> dict:
    """Register a firmware artifact in the builds registry (candidate)."""
    bundle = _user_bundle(req)
    if store.get_build(bundle.version) is not None:
        raise HTTPException(409, f"build {bundle.version} is already registered")
    build = make_build(bundle, commit_sha=req.commit_sha, branch=req.branch,
                       author=req.author or _triggered_by(request))
    store.save_build(build)
    store.audit("build:registered",
                f"{bundle.version} registered by {build['author'] or 'console'}"
                + (f" ({req.branch}@{req.commit_sha})" if req.commit_sha else ""))
    return _public_build(build)


@app.get("/api/builds/{version}")
def get_build(version: str = Path(pattern=VERSION_PATTERN)) -> dict:
    build = store.get_build(version)
    if build is None:
        raise HTTPException(404, f"build {version} is not registered")
    return _public_build(build)


@app.post("/api/builds/{version}/deploy", dependencies=AUTH)
def deploy_build(req: GateDeployRequest, request: Request,
                 version: str = Path(pattern=VERSION_PATTERN)) -> dict:
    """Run the regression gate for a registered build.

    Flash hook -> suite vs golden baseline -> promote to last-known-good,
    or auto-rollback + verification. The first build on an empty station
    establishes the golden baseline."""
    build = store.get_build(version)
    if build is None:
        raise HTTPException(404, f"build {version} is not registered")
    bundle = bundle_of(build)
    if SIGNING_KEY:
        # Registered signature must still verify against the stored params;
        # a tampered registry record fails here instead of being re-signed.
        if not bundle.verify_signature(SIGNING_KEY):
            raise HTTPException(
                403, f"build {version} has no valid HMAC signature; "
                     "refusing to flash")
    else:
        bundle.seal()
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
def suite(name: str | None = Query(default=None, max_length=40)) -> dict:
    s = _suite(name)
    return {"name": s.name, "description": s.description,
            "cases": [{"id": c.id, "name": c.name, "stimulus": c.stimulus,
                       "amplitude": c.amplitude, "tags": c.tags} for c in s.cases]}


@app.get("/api/presets")
def presets() -> dict:
    return {v: load_firmware(p).to_dict() for v, p in PRESETS.items()}


@app.post("/api/baseline", dependencies=AUTH)
def baseline(req: DeployRequest) -> dict:
    bundle = _user_bundle(req)
    _ensure_build(bundle, req.triggered_by)
    try:
        run = manager.establish_baseline(bundle, _suite(req.suite),
                                         triggered_by=req.triggered_by)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
    _sync("baseline_established", bundle.version, run.run_id)
    return {"run": run.to_dict(), "state": _state()}


@app.post("/api/deploy", dependencies=AUTH)
def deploy(req: DeployRequest) -> dict:
    """Deploy a candidate build; auto-rolls back on any regression."""
    bundle = _user_bundle(req)
    _ensure_build(bundle, req.triggered_by)
    try:
        outcome = manager.deploy(bundle, _suite(req.suite),
                                 triggered_by=req.triggered_by)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(409, str(exc)) from exc
    _sync(outcome.action, bundle.version, outcome.run.run_id)
    return _outcome(outcome)


@app.post("/api/deploy-preset/{version}", dependencies=AUTH)
def deploy_preset(version: str, suite: str | None = Query(default=None, max_length=40)) -> dict:
    if version not in PRESETS:
        raise HTTPException(404, f"unknown preset {version}")
    bundle = _seal_trusted(load_firmware(PRESETS[version]))  # trusted server-side presets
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
    _ensure_build(_seal_trusted(load_firmware(PRESETS["v1.0.0"])))
    run = manager.establish_baseline(
        _seal_trusted(load_firmware(PRESETS["v1.0.0"])), suite_obj)
    _sync("baseline_established", "v1.0.0", run.run_id)
    steps.append({"step": "baseline", "action": "baseline_established",
                  "active_version": "v1.0.0", "run": run.to_dict()})
    for version in ("v1.1.0", "v1.1.1"):
        _ensure_build(_seal_trusted(load_firmware(PRESETS[version])))
        outcome = manager.deploy(
            _seal_trusted(load_firmware(PRESETS[version])), suite_obj)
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
    model_config = ConfigDict(extra="forbid")

    repetitions: int = Field(default=30, ge=5, le=200)
    suite: str | None = Field(default=None, max_length=40)


@app.post("/api/repeatability", dependencies=AUTH)
def repeatability(req: RepeatabilityRequest) -> dict:
    """Cpk process-capability study on the active firmware."""
    if dut.current_version() == "unprovisioned":
        raise HTTPException(409, "deploy a build first, then run the study")
    return repeatability_study(Runner(dut), _suite(req.suite), req.repetitions)


@app.get("/api/trends")
def trends(case_id: str | None = Query(default=None, max_length=80),
           metric: str = Query(default="steady_state", max_length=80),
           suite: str | None = Query(default=None, max_length=40)) -> dict:
    """SPC trend of one metric across stored runs, with control limits."""
    suite_obj = _suite(suite)
    case_id = case_id or suite_obj.cases[0].id
    baseline = store.get_baseline(suite_obj.name)
    baseline_value = baseline[1].get(case_id, {}).get(metric) if baseline else None
    runs = [r for r in store.all_runs(100) if r["suite"] == suite_obj.name]
    return trend_series(runs, case_id, metric, baseline_value)


@app.get("/api/runs")
def runs(limit: int = Query(default=20, ge=1, le=200)) -> list[dict]:
    return store.history(limit)


@app.get("/api/runs/{run_id}")
def get_run(run_id: str = Path(pattern=r"^[A-Za-z0-9_\-]{1,64}$")) -> dict:
    run = store.get_run(run_id)
    if run is None:
        raise HTTPException(404, "run not found")
    return run


@app.get("/api/deployments")
def deployments(limit: int = Query(default=20, ge=1, le=200)) -> list[dict]:
    return store.deployments(limit)


@app.get("/api/audit")
def audit(limit: int = Query(default=50, ge=1, le=200)) -> list[dict]:
    return store.audit_log(limit)


# Local/Docker: serve the frontend from the same process.
# On Vercel, public/ is served by the CDN and only /api/* reaches this app.
_public = ROOT / "public"
if _public.exists() and not os.environ.get("VERCEL"):
    app.mount("/", StaticFiles(directory=_public, html=True), name="frontend")
