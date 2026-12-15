"""The provider API key, read from the file the kubelet mounts (docs/specs/config.md, "Runtime options").

The chart mounts the Secret named by `remediation.provider.apiKeySecret` as
`/etc/kubepulse/llm/apiKey` (`kubepulse serve --llm-api-key-file`). Core never reads Secrets through
the API. The file is re-read when its modification time or size changes (Secret rotation). The key
is never logged, never put in an error and never returned by the API; `repr()` hides it.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

log = logging.getLogger(__name__)


class ApiKeyFile:
    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._key: str | None = None
        self._stamp: tuple[float, int] | None = None
        self._missing_logged = False

    def __repr__(self) -> str:
        return f"ApiKeyFile(configured={self.path is not None})"

    def get(self) -> str | None:
        """The key, or None when no file is configured, it is missing, unreadable or empty."""
        if self.path is None:
            return None
        try:
            stat = self.path.stat()
        except OSError:
            with self._lock:
                if not self._missing_logged:
                    log.info("remediation: no provider API key file mounted; requests carry no key")
                    self._missing_logged = True
                self._key, self._stamp = None, None
            return None
        stamp = (stat.st_mtime, stat.st_size)
        with self._lock:
            if stamp != self._stamp:
                try:
                    text = self.path.read_text(encoding="utf-8").strip()
                except (OSError, UnicodeError):
                    log.error("remediation: the provider API key file is unreadable")
                    return None
                self._key = text or None
                self._stamp = stamp
                self._missing_logged = False
                if self._key is None:
                    log.error("remediation: the provider API key file is empty")
            return self._key
