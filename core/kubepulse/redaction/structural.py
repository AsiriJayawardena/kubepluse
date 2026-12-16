"""Credential-bearing values found by their place in an object, not by their shape (data-formats §6).

The text masks in `redactor.py` find secrets by pattern (`password=x`, `Bearer x`, JWTs, long random
runs). A credential that is a short, ordinary-looking list item escapes them: `args: ["--password",
"hunter2xyz"]`, or a probe header `{name: Authorization, value: "Basic ..."}`. `scrub_credentials`
replaces such values by their position in the object:

- **`{name, value}` entries** of any list whose `name` says the value is a credential (it contains
  `auth`, `token`, `secret`, `key`, `password`, `passwd`, `cookie` or `credential`, in any case):
  the `value` becomes "<redacted>". That covers probe and lifecycle `httpGet.httpHeaders`, and CRD
  shapes that use the same form. Env entries are already "<redacted>" by reduction (§1).
- **`command` and `args`** lists of strings: the NodeFacts flag rule (§2, `redact_flags`): the value
  part of a sensitive `--flag=value`, the item after a sensitive `--flag`, and any item that is a
  path to a key, certificate or token file or looks like a JWT. Flag names stay. A short flag such
  as `-p` is not sensitive by name (it is a port as often as a password), so its value stays.

Like reduction, this always runs on what a pack shows, whatever `remediation.redaction` says: it is
not a mask a user can switch off. Standard library and `kubepulse.snapshot` only.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final

from kubepulse.snapshot.formats import REDACTED
from kubepulse.snapshot.nodefacts import redact_flags

SENSITIVE_ENTRY_NAME: Final = re.compile(r"(?i)auth|token|secret|key|password|passwd|cookie|credential")
FLAG_LISTS: Final = frozenset({"command", "args"})


def _scrub_entry(item: Any) -> Any:
    """A `{name, value}` list entry with its value redacted when the name names a credential."""
    if not isinstance(item, dict):
        return item
    name = item.get("name")
    value = item.get("value")
    sensitive = isinstance(name, str) and bool(SENSITIVE_ENTRY_NAME.search(name))
    if sensitive and value is not None and value != REDACTED:
        return {**item, "value": REDACTED}
    return item


def scrub_credentials(value: Any) -> Any:
    """A deep copy of a JSON-like value with credential-bearing values replaced by "<redacted>"."""
    if isinstance(value, Mapping):
        out: dict[Any, Any] = {}
        for key, child in value.items():
            if (
                key in FLAG_LISTS
                and isinstance(child, list)
                and child
                and all(isinstance(item, str) for item in child)
            ):
                out[key] = list(redact_flags(child))
            else:
                out[key] = scrub_credentials(child)
        return out
    if isinstance(value, list | tuple):
        return [_scrub_entry(scrub_credentials(item)) for item in value]
    return value
