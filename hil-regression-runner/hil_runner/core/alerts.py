"""Webhook alerts for deployment events (Slack / Teams / generic JSON).

Set HIL_WEBHOOK_URL (or station.json "webhook_url"). On baseline,
promotion, rollback, flash failure and scheduled regression the station
POSTs JSON with a Slack/Teams-compatible ``text`` field plus structured
fields. Delivery is fire-and-forget on a daemon thread with a short
timeout: a dead webhook must never block or fail a deployment. Failures
are written to the audit log.
"""
from __future__ import annotations

import json
import threading
import urllib.parse
import urllib.request
from collections.abc import Callable


class WebhookNotifier:
    def __init__(self, url: str, timeout_s: float = 5.0,
                 audit: Callable[[str, str], None] | None = None) -> None:
        # Operator-configured, but still refuse non-HTTP schemes so a
        # typo'd/hostile config cannot turn alerts into file:// reads.
        if urllib.parse.urlparse(url).scheme not in ("http", "https"):
            raise ValueError("webhook URL must start with http:// or https://")
        self.url = url
        self.timeout_s = float(timeout_s)
        self.audit = audit

    def _post(self, payload: dict) -> bool:
        request = urllib.request.Request(
            self.url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                return 200 <= response.status < 300
        except Exception as exc:  # noqa: BLE001 - alerting must never be fatal
            if self.audit:
                # Exception text can embed the webhook URL (a secret for
                # Slack/Teams); audit is publicly readable, so log type only.
                self.audit("webhook:failed",
                           f"{payload.get('event')}: {type(exc).__name__}")
            return False

    def notify(self, event: str, text: str, *, wait: bool = False,
               **fields) -> bool | None:
        """Send an alert. Returns delivery success when wait=True, else None."""
        payload = {"text": text, "event": event, "source": "hil-regression-runner",
                   **fields}
        if wait:
            return self._post(payload)
        thread = threading.Thread(target=self._post, args=(payload,), daemon=True)
        thread.start()
        return None
