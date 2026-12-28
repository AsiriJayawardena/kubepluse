"""`/healthz`, `/readyz` and `/metrics` of the fixer, on one port, with the standard library only.

A standby pod is ready: it answers, and it waits for the Lease. An outage of the API server makes a pod
unready and leaves it alive, because a restart would not help.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Final

from prometheus_client import CONTENT_TYPE_LATEST

LOOP_S: Final = 30.0  # the event loop beats every second
STEP_S: Final = 180.0  # the timeouts of all requests of one step add up to 130 s
CONTACT_S: Final = 30.0  # the Lease is renewed every 2 s


class Health:
    """What the probes ask. The event loop and the fixer's thread write it, the web server reads it."""

    def __init__(self, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._monotonic = monotonic
        self._beat = self._step = monotonic()
        self._contact: float | None = None
        self.leads = False
        self.lists = True  # the last list of the RemediationFix objects succeeded
        self.unguarded = ""  # why the admission policy is not proven to be at work

    def beat(self) -> None:
        """The event loop, which renews the Lease, is not stuck."""
        self._beat = self._monotonic()

    def step(self) -> None:
        """The fixer begins another step."""
        self._step = self._monotonic()

    def contact(self) -> None:
        """The API server answered a request about the Lease."""
        self._contact = self._monotonic()

    def not_alive(self) -> str:
        """Why this process needs a restart, or nothing."""
        now = self._monotonic()
        if now - self._beat > LOOP_S:
            return "the event loop is stuck"
        if self.leads and now - self._step > STEP_S:
            return "a step does not end"
        return ""

    def not_ready(self) -> str:
        if self._contact is None or self._monotonic() - self._contact > CONTACT_S:
            return "the API server does not answer"
        if self.leads and not self.lists:
            return "the RemediationFix objects cannot be listed"
        if self.leads and self.unguarded:
            return f"no change is made: {self.unguarded}"
        return self.not_alive()


def serve(health: Health, metrics: Callable[[], bytes], port: int) -> ThreadingHTTPServer:
    """Answer the probes and the scraper from threads of their own. The caller shuts the server down."""

    class Handler(BaseHTTPRequestHandler):
        timeout = 10

        def do_GET(self) -> None:
            path = self.path.partition("?")[0]
            if path == "/metrics":
                self._answer(200, metrics(), CONTENT_TYPE_LATEST)
            elif path in ("/healthz", "/readyz"):
                problem = health.not_alive() if path == "/healthz" else health.not_ready()
                self._answer(503 if problem else 200, (problem or "ok").encode(), "text/plain")
            else:
                self._answer(404, b"not found", "text/plain")

        def _answer(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: object) -> None:
            """No log line for every probe."""

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)  # noqa: S104 - the kubelet probes the pod's address
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="health", daemon=True).start()
    return server
