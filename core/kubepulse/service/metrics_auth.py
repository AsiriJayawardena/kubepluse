"""Metrics-store credentials (`kubepulse serve --metrics-auth-dir`, docs/specs/config.md "Runtime options").

The chart mounts the Secret `kubepulse-vm-auth` at `/etc/kubepulse/metrics-auth` when
`platform.metricsAuth.enabled` is set: the files `username` and `password`. `PromqlClient` asks
`BasicAuthFiles.header()` before every request and sends `Authorization: Basic ...` to the
configured `collection.prometheusUrl` only (it follows no redirects and no proxy).

- **Start-up:** `check()` refuses a directory where either file is missing, unreadable or empty.
- **Rotation:** the files are re-read when the modification time or size of either changes (the
  kubelet swaps a Secret volume atomically). A read that fails later keeps the last good pair, so a
  half-finished rotation never drops the header; the failure is logged once, by class.
- **Secrecy:** the values are never logged, never put in an error and never returned; `repr()`
  shows only whether credentials are loaded, and errors never name the directory.
"""

from __future__ import annotations

import base64
import logging
import threading
from pathlib import Path
from typing import Final

log = logging.getLogger(__name__)

USERNAME_FILE: Final = "username"
PASSWORD_FILE: Final = "password"  # noqa: S105 - a file name, not a password


class MetricsAuthError(Exception):
    """The credentials directory is not usable. The message names no path and no value."""


Stamp = tuple[int, int, int, int]


class BasicAuthFiles:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._lock = threading.Lock()
        self._stamp: Stamp | None = None
        self._header: str | None = None
        self._failure_logged = False

    def __repr__(self) -> str:
        return f"BasicAuthFiles(loaded={self._header is not None})"

    def _stamp_now(self) -> Stamp:
        user = (self.directory / USERNAME_FILE).stat()
        password = (self.directory / PASSWORD_FILE).stat()
        return (user.st_mtime_ns, user.st_size, password.st_mtime_ns, password.st_size)

    def _read(self) -> str:
        """The header value from the files; MetricsAuthError when a file is missing or empty."""
        try:
            username = (self.directory / USERNAME_FILE).read_text(encoding="utf-8").strip()
            password = (self.directory / PASSWORD_FILE).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            raise MetricsAuthError(
                "the metrics-store credentials are not readable: --metrics-auth-dir needs the files "
                "username and password"
            ) from None
        if not username or not password:
            raise MetricsAuthError(
                "the metrics-store credentials are incomplete: --metrics-auth-dir needs non-empty "
                "username and password files"
            )
        if ":" in username:
            raise MetricsAuthError("the metrics-store username may not contain ':' (HTTP basic auth)")
        token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
        return f"Basic {token}"

    def check(self) -> None:
        """Load the credentials now; MetricsAuthError when they are missing or empty (start-up)."""
        with self._lock:
            try:
                stamp = self._stamp_now()
            except OSError:
                raise MetricsAuthError(
                    "the metrics-store credentials are missing: --metrics-auth-dir needs the files "
                    "username and password"
                ) from None
            self._header = self._read()
            self._stamp = stamp

    def header(self) -> str | None:
        """`Basic ...` for the Authorization header, re-read when the files changed.

        None only when no pair was ever loaded and the files cannot be read now.
        """
        with self._lock:
            try:
                stamp = self._stamp_now()
                if stamp != self._stamp:
                    self._header = self._read()
                    self._stamp = stamp
                    self._failure_logged = False
            except (OSError, MetricsAuthError) as exc:
                if not self._failure_logged:
                    log.error(
                        "metrics-store credentials could not be re-read (%s); keeping the last ones",
                        exc.__class__.__name__,
                    )
                    self._failure_logged = True
            return self._header
