"""Redaction layer applied to everything that leaves the cluster (AGENTS.md rule 14, ADR-0005 §5).

`Redactor` masks one pack (or PR body, or export) with deterministic placeholders and keeps the
reverse map in memory only. See `redactor.py` for the masks.
"""

from kubepulse.redaction.redactor import DEFAULT_MASK, MASK_KINDS, PLACEHOLDER_RE, Redactor

__all__ = ["DEFAULT_MASK", "MASK_KINDS", "PLACEHOLDER_RE", "Redactor"]
