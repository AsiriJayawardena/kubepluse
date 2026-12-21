"""Credentials read from files the kubelet mounts (docs/specs/config.md, "Runtime options").

- The provider API key: the Secret named by `remediation.provider.apiKeySecret`, mounted as
  `/etc/kubepulse/llm/apiKey` (`kubepulse serve --llm-api-key-file`).
- The Git host token: the Secret named by `remediation.gitops.tokenSecret`, mounted as
  `/etc/kubepulse/gitops/token` (`kubepulse serve --gitops-token-file`).

Core never reads Secrets through the API. A file is re-read when its modification time or size
changes (Secret rotation). The value is never logged, never put in an error and never returned by
the API; `repr()` hides it, and the log lines name what is missing, never the path.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

log = logging.getLogger(__name__)


class ApiKeyFile:
    def __init__(
        self, path: Path | None, *, what: str = "provider API key", area: str = "remediation"
    ) -> None:
        self.path = path
        self.what = what
        self.area = area
        self._lock = threading.Lock()
        self._key: str | None = None
        self._stamp: tuple[float, int] | None = None
        self._missing_logged = False

    def __repr__(self) -> str:
        return f"{type(self).__name__}(configured={self.path is not None})"

    def present(self) -> bool:
        """Whether the file holds a value now (blocking: a stat, and a read when it changed)."""
        return self.get() is not None

    def get(self) -> str | None:
        """The value, or None when no file is configured, it is missing, unreadable or empty."""
        if self.path is None:
            return None
        try:
            stat = self.path.stat()
        except OSError:
            with self._lock:
                if not self._missing_logged:
                    log.info("%s: no %s file mounted; requests carry none", self.area, self.what)
                    self._missing_logged = True
                self._key, self._stamp = None, None
            return None
        stamp = (stat.st_mtime, stat.st_size)
        with self._lock:
            if stamp != self._stamp:
                try:
                    text = self.path.read_text(encoding="utf-8").strip()
                except (OSError, UnicodeError):
                    log.error("%s: the %s file is unreadable", self.area, self.what)
                    return None
                self._key = text or None
                self._stamp = stamp
                self._missing_logged = False
                if self._key is None:
                    log.error("%s: the %s file is empty", self.area, self.what)
            return self._key


def git_token_file(path: Path | None) -> ApiKeyFile:
    """The Git host token for pull-request mode (`--gitops-token-file`)."""
    return ApiKeyFile(path, what="Git token", area="pull-request mode")
