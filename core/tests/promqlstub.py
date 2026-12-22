"""A stub metrics store: a real HTTP server on localhost that answers from a script.

`respond(path, params)` returns `(status, body, delay_seconds)`. Every request is recorded in
`requests` as `(path, params)` so tests can check the PromQL that core sent, and its `Host` header in
`hosts`. With `tls` (a server-side `ssl.SSLContext`) it serves https.
"""

from __future__ import annotations

import ssl
import threading
import time
import urllib.parse
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from conftest import DATA_DIR

DATA = DATA_DIR / "promql"

Response = tuple[int, bytes, float]
Responder = Callable[[str, dict[str, str]], Response]


def recorded(name: str) -> bytes:
    return (DATA / name).read_bytes()


def ok(name: str) -> Response:
    return 200, recorded(name), 0.0


class StubStore:
    """`require_auth`, when set, is the exact `Authorization` value the store accepts (401 otherwise),
    like VictoriaMetrics with `-httpAuth.*`; tests change it to rotate the credentials."""

    def __init__(
        self, respond: Responder, *, require_auth: str | None = None, tls: ssl.SSLContext | None = None
    ) -> None:
        self.respond = respond
        self.tls = tls
        self.require_auth = require_auth
        self.redirect_to: str | None = None  # sent as Location with every answer when set
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.authorization: list[str | None] = []  # the Authorization header of each request
        self.hosts: list[str | None] = []  # the Host header of each request
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
                stub.requests.append((parsed.path, params))
                stub.hosts.append(self.headers.get("Host"))
                presented = self.headers.get("Authorization")
                stub.authorization.append(presented)
                if stub.require_auth is not None and presented != stub.require_auth:
                    status, body, delay = 401, b'{"error": "Unauthorized"}', 0.0
                else:
                    status, body, delay = stub.respond(parsed.path, params)
                if delay:
                    time.sleep(delay)
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    if stub.redirect_to is not None:
                        self.send_header("Location", stub.redirect_to)
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:  # the client gave up (timeout test)
                    pass

            def log_message(self, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        if tls is not None:
            self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"{'https' if self.tls is not None else 'http'}://127.0.0.1:{self.port}"

    @property
    def port(self) -> int:
        return int(self.server.server_address[1])

    def __enter__(self) -> StubStore:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
