"""Default paths and ports of kubepulse-core (docs/specs/config.md, "Runtime options").

Standard library only, so the CLI can show them in `kubepulse serve --help` without importing the
service stack.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

DEFAULT_CONFIG: Final = Path("/etc/kubepulse/config.yaml")
DEFAULT_DATA_DIR: Final = Path("/var/lib/kubepulse-core")
DEFAULT_KB_DIR: Final = Path("/opt/kubepulse/kb")
DEFAULT_UI_DIR: Final = Path("/opt/kubepulse/ui")
DEFAULT_TOKEN_FILE: Final = Path("/etc/kubepulse/auth/token")
DEFAULT_LLM_API_KEY_FILE: Final = Path("/etc/kubepulse/llm/apiKey")
DEFAULT_GITOPS_TOKEN_FILE: Final = Path("/etc/kubepulse/gitops/token")
API_PORT: Final = 8080
METRICS_PORT: Final = 8081
