"""Security regressions: headers/CORS, validation, signing, rate limits."""
import json
import sys

import pytest

from hil_runner.core.alerts import WebhookNotifier
from hil_runner.core.flasher import Flasher
from hil_runner.core.models import FirmwareBundle
from hil_runner.registry import bundle_of, make_build

GOOD = {"gain": 1.002, "offset": 0.001, "time_constant_s": 0.048,
        "noise_std": 0.0018, "saturation": 10.0, "temperature_c": 41.0}


def _fresh_client(monkeypatch, env):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    for key in ("HIL_API_KEY", "HIL_SIGNING_KEY", "HIL_CORS_ORIGINS",
                "HIL_BACKEND", "HIL_FLASH_CMD", "MONGODB_URI", "HIL_DB"):
        monkeypatch.delenv(key, raising=False)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    sys.modules.pop("hil_runner.api", None)
    from fastapi.testclient import TestClient

    from hil_runner.api import app
    return TestClient(app)


def test_security_headers_and_no_wildcard_cors(monkeypatch):
    client = _fresh_client(monkeypatch, {})
    try:
        res = client.get("/api/health")
        assert res.status_code == 200
        assert res.headers["x-content-type-options"] == "nosniff"
        assert res.headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in res.headers["content-security-policy"]
        assert "script-src 'self'" in res.headers["content-security-policy"]
        assert res.headers["referrer-policy"] == "no-referrer"
        assert "camera=()" in res.headers["permissions-policy"]
        assert "access-control-allow-origin" not in res.headers
        preflight = client.options(
            "/api/builds",
            headers={"Origin": "https://evil.example",
                     "Access-Control-Request-Method": "POST"})
        assert preflight.headers.get("access-control-allow-origin") != "*"
        station = res.json()["station"]
        assert "host" not in station and "port" not in station
    finally:
        sys.modules.pop("hil_runner.api", None)


def test_input_validation(monkeypatch):
    client = _fresh_client(monkeypatch, {})
    ip = {"X-Forwarded-For": "203.0.113.10"}
    try:
        # Path/argv/SCPI injection through a version string.
        for version in ("../evil", "v1 --flag", 'v1"\nOUTPut OFF', "v1/x"):
            res = client.post("/api/builds", headers=ip,
                              json={"version": version, "params": GOOD})
            assert res.status_code == 422, version
        # Unknown fields and oversized text are rejected.
        res = client.post("/api/builds", headers=ip, json={
            "version": "v8.0.0", "params": GOOD, "is_admin": True})
        assert res.status_code == 422
        res = client.post("/api/builds", headers=ip, json={
            "version": "v8.0.0", "params": GOOD, "notes": "x" * 501})
        assert res.status_code == 422
        # Non-finite params (raw JSON NaN) are rejected.
        res = client.post("/api/builds", headers={**ip,
                                                  "Content-Type": "application/json"},
                          content='{"version": "v8.0.0", "params": {"gain": NaN}}')
        assert res.status_code == 422
        # Bounded list limits.
        assert client.get("/api/runs?limit=100000").status_code == 422
        assert client.get("/api/runs?limit=-1").status_code == 422
        assert client.get("/api/runs?limit=5").status_code == 200
    finally:
        sys.modules.pop("hil_runner.api", None)


def test_signing_key_requires_presigned_bundle(monkeypatch):
    key = "test-signing-key"
    client = _fresh_client(monkeypatch, {"HIL_SIGNING_KEY": key})
    ip = {"X-Forwarded-For": "203.0.113.11"}
    try:
        # Server must not sign user-supplied params on request.
        res = client.post("/api/builds", headers=ip,
                          json={"version": "v8.1.0", "params": GOOD})
        assert res.status_code == 403
        # Unsigned pasted bundle is rejected too.
        unsigned = FirmwareBundle("v8.1.0", dict(GOOD)).seal().to_dict()
        res = client.post("/api/builds", headers=ip,
                          json={"version": "v8.1.0", "bundle": unsigned})
        assert res.status_code == 403
        # A genuinely pre-signed bundle registers, deploys, and its HMAC
        # signature is never echoed back.
        signed = FirmwareBundle("v8.1.0", dict(GOOD)).sign(key).to_dict()
        res = client.post("/api/builds", headers=ip,
                          json={"version": "v8.1.0", "bundle": signed})
        assert res.status_code == 201, res.text
        assert "signature" not in res.json()
        assert res.json()["signed"] is True
        builds = client.get("/api/builds").json()
        assert all("signature" not in b for b in builds)
        outcome = client.post("/api/builds/v8.1.0/deploy", headers=ip, json={})
        assert outcome.status_code == 200, outcome.text
    finally:
        sys.modules.pop("hil_runner.api", None)


def test_bundle_of_does_not_reseal_tampered_params():
    key = "test-signing-key"
    build = make_build(FirmwareBundle("v8.2.0", dict(GOOD)).sign(key))
    build["params"]["gain"] = 9.9  # tamper after signing
    assert bundle_of(build).verify_signature(key) is False


def test_flasher_version_cannot_inject_argv(tmp_path):
    script = tmp_path / "echo_argv.py"
    script.write_text("import json, sys; print(json.dumps(sys.argv[1:]))\n")
    bundle = FirmwareBundle('v1 --evil "x"', {"gain": 1.0}).seal()
    result = Flasher(f"{sys.executable} {script} {{version}}").flash(bundle)
    assert json.loads(result.output) == ['v1 --evil "x"']


def test_webhook_rejects_non_http_scheme():
    with pytest.raises(ValueError, match="http"):
        WebhookNotifier("file:///etc/passwd")


def test_expensive_endpoint_rate_limit(monkeypatch):
    client = _fresh_client(monkeypatch, {})
    ip = {"X-Forwarded-For": "203.0.113.12"}
    try:
        codes = [client.post("/api/reset", headers=ip).status_code
                 for _ in range(11)]
        assert codes[:10] == [200] * 10
        assert codes[10] == 429
    finally:
        sys.modules.pop("hil_runner.api", None)
