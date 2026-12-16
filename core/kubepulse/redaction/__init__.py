"""Redaction layer applied to everything that leaves the cluster (AGENTS.md rule 14, ADR-0005 §5).

`Redactor` masks one pack (or PR body, or export) with deterministic placeholders and keeps the
reverse map in memory only. See `redactor.py` for the masks. `scrub_credentials` replaces values
that are credentials by their place in an object (flag values in `command`/`args`, `{name, value}`
entries such as probe headers); it always runs, whatever the masks (`structural.py`).
"""

from kubepulse.redaction.redactor import DEFAULT_MASK, MASK_KINDS, PLACEHOLDER_RE, Redactor
from kubepulse.redaction.structural import scrub_credentials

__all__ = ["DEFAULT_MASK", "MASK_KINDS", "PLACEHOLDER_RE", "Redactor", "scrub_credentials"]
