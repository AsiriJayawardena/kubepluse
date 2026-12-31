"""A person's side of KubePulse's HTTP API, for scripts on sandbox clusters.

hack/smoke_approve.py and experiments/e3/live.py use it. The token is sent in a header and never printed.
Only the standard library is used, so `python -I` can run it.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any


class Wrong(Exception):
    """A check that did not hold, or an answer that did not come."""


def must(right: bool, text: str) -> None:
    if not right:
        raise Wrong(text)


def wait(what: str, done: Callable[[], Any], seconds: float, every: float = 2) -> Any:
    """What `done` returns, as soon as that is true."""
    until = time.monotonic() + seconds
    while not (found := done()):
        must(time.monotonic() < until, f"not within {seconds:.0f} s: {what}")
        time.sleep(every)
    return found


class Api:
    """`/api/v1` of one core. `patience` is how long a lost connection is tried again: core can be away for a
    moment, when it restarts or its port-forward ends."""

    def __init__(self, url: str, token: str, *, patience: float = 60) -> None:
        self._url, self._token, self._patience = url, token, patience

    def request(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        """(status, answer). A POST is sent again only when the connection was refused, so never twice."""
        request = urllib.request.Request(  # noqa: S310 - the address of the port-forward
            self._url + "/api/v1" + path,
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"},
        )
        until = time.monotonic() + self._patience
        while True:
            try:
                with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310
                    return answer.status, json.load(answer)
            except urllib.error.HTTPError as error:
                return error.code, json.loads(error.read() or b"null")
            except (OSError, json.JSONDecodeError) as error:
                refused = isinstance(getattr(error, "reason", error), ConnectionRefusedError)
                if time.monotonic() > until or (method != "GET" and not refused):
                    raise Wrong(f"{method} {path}: no answer ({error.__class__.__name__})") from None
                time.sleep(1)

    def get(self, path: str) -> Any:
        status, found = self.request("GET", path)
        must(status == 200, f"GET {path}: {status} {found}")
        return found
