"""Authentication and authorization (docs/specs/api.md, `dashboard.auth.mode`).

- `none`: reads are open (the Service is ClusterIP only and reached through port-forward); every
  write answers 403.
- `token`: reads and writes need `Authorization: Bearer <token>`. The token is read from a file
  the kubelet mounts from the Secret named by `dashboard.auth.tokenSecret`; it is re-read when the
  file changes (Secret rotation). It is compared in constant time, accepted only in the header
  (never in a query string), never logged and never returned.
- `oidc`: 501 for now (phased: the auth-proxy integration lands with the Phase 4 dashboard work).

Health, readiness and the OpenAPI document need no authentication.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import threading
from pathlib import Path

from fastapi import Request

from kubepulse.api.problems import ProblemError
from kubepulse.service.settings import AuthMode

log = logging.getLogger(__name__)


class Authenticator:
    def __init__(self, mode: AuthMode, token_file: Path | None = None) -> None:
        self.mode = mode
        self.token_file = token_file
        self._lock = threading.Lock()
        self._digest: bytes | None = None
        self._stamp: tuple[float, int] | None = None

    def _token_digest(self) -> bytes | None:
        """sha256 of the mounted token, re-read when the file changes; None when unusable."""
        if self.token_file is None:
            return None
        try:
            stat = self.token_file.stat()
        except OSError:
            log.error("auth: the token file is missing or unreadable")
            return None
        stamp = (stat.st_mtime, stat.st_size)
        with self._lock:
            if stamp != self._stamp:
                try:
                    token = self.token_file.read_bytes().strip()
                except OSError:
                    log.error("auth: the token file is unreadable")
                    return None
                self._digest = hashlib.sha256(token).digest() if token else None
                self._stamp = stamp
                if self._digest is None:
                    log.error("auth: the token file is empty")
            return self._digest

    def _check_token(self, request: Request) -> None:
        header = request.headers.get("authorization", "")
        scheme, _, presented = header.partition(" ")
        expected = self._token_digest()
        unauthorized = ProblemError(
            401,
            "a bearer token is required",
            problem_type="unauthorized",
            headers={"WWW-Authenticate": 'Bearer realm="kubepulse"'},
        )
        if scheme.lower() != "bearer" or not presented.strip() or expected is None:
            raise unauthorized
        digest = hashlib.sha256(presented.strip().encode("utf-8")).digest()
        if not hmac.compare_digest(digest, expected):
            raise unauthorized

    def authorize_read(self, request: Request) -> str:
        """Returns the actor name; raises ProblemError."""
        if self.mode == "none":
            return "anonymous"
        if self.mode == "token":
            self._check_token(request)
            return "token"
        raise ProblemError(
            501, "dashboard.auth.mode oidc is not implemented yet", problem_type="not-implemented"
        )

    def authorize_write(self, request: Request) -> str:
        if self.mode == "none":
            raise ProblemError(
                403,
                "writes are disabled when dashboard.auth.mode is none; use token or oidc",
                problem_type="writes-disabled",
            )
        return self.authorize_read(request)


async def require_read(request: Request) -> str:
    auth: Authenticator = request.app.state.auth
    return auth.authorize_read(request)


async def require_write(request: Request) -> str:
    auth: Authenticator = request.app.state.auth
    return auth.authorize_write(request)
