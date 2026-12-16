"""A stub OpenAI-compatible server: a real HTTP server on localhost that answers from a script.

`StubProvider(script)` serves `POST /v1/chat/completions`. Each request takes the next scripted
`Reply` (the last one repeats). A reply can depend on the request (`when_structured` answers
requests that carry `response_format`, `when_plain` those that do not), so the structured-output
fallback is testable. Every request body and its headers are recorded.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass
class Reply:
    status: int = 200
    body: bytes = b""
    delay: float = 0.0
    headers: dict[str, str] = field(default_factory=dict)


def completion(content: str, *, model: str = "stub-model", usage: bool = True) -> Reply:
    document: dict[str, Any] = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": model,
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
        ],
    }
    if usage:
        document["usage"] = {"prompt_tokens": 1200, "completion_tokens": 340, "total_tokens": 1540}
    return Reply(200, json.dumps(document).encode())


def error(status: int, *, retry_after: str | None = None) -> Reply:
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    body = json.dumps({"error": {"message": "stub error with prompt echo SECRET-ECHO"}}).encode()
    return Reply(status, body, headers=headers)


@dataclass
class Recorded:
    body: dict[str, Any]
    headers: dict[str, str]


class StubProvider:
    def __init__(
        self,
        script: Sequence[Reply] = (),
        *,
        when_structured: Reply | None = None,
        when_plain: Reply | None = None,
    ) -> None:
        self.script = list(script)
        self.when_structured = when_structured
        self.when_plain = when_plain
        self.requests: list[Recorded] = []
        self._lock = threading.Lock()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                body = json.loads(raw) if raw else {}
                reply = stub.next_reply(self.path, body, dict(self.headers.items()))
                if reply.delay:
                    time.sleep(reply.delay)
                try:
                    self.send_response(reply.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(reply.body)))
                    for key, value in reply.headers.items():
                        self.send_header(key, value)
                    self.end_headers()
                    self.wfile.write(reply.body)
                except OSError:  # the client gave up (timeout test)
                    pass

            def log_message(self, *args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def next_reply(self, path: str, body: dict[str, Any], headers: dict[str, str]) -> Reply:
        with self._lock:
            self.requests.append(Recorded(body, {k.lower(): v for k, v in headers.items()}))
            if path != "/v1/chat/completions":
                return Reply(404, b'{"error": "not found"}')
            if "response_format" in body and self.when_structured is not None:
                return self.when_structured
            if "response_format" not in body and self.when_plain is not None:
                return self.when_plain
            if len(self.script) > 1:
                return self.script.pop(0)
            return self.script[0] if self.script else Reply(500, b"{}")

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def __enter__(self) -> StubProvider:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
