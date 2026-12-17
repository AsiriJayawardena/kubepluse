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
  as `-p` is not sensitive by name (it is a port as often as a password), so its value stays. The
  script after a shell's `-c` (`sh`, `bash`, `ash`, `dash`, `zsh`, or the args form `["-c", script]`)
  is `shlex`-split, flag-redacted (and `PASSWORD=x` assignments) and re-joined; a script that
  cannot be split is redacted whole.

Like reduction, this always runs on what a pack shows, whatever `remediation.redaction` says: it is
not a mask a user can switch off. Standard library and `kubepulse.snapshot` only.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Mapping
from typing import Any, Final

from kubepulse.snapshot.formats import REDACTED
from kubepulse.snapshot.nodefacts import is_sensitive_name, redact_flags

SENSITIVE_ENTRY_NAME: Final = re.compile(r"(?i)auth|token|secret|key|password|passwd|cookie|credential")
FLAG_LISTS: Final = frozenset({"command", "args"})


_SHELLS: Final = frozenset({"sh", "bash", "ash", "dash", "zsh"})
_DASH_C: Final = re.compile(r"-[A-Za-z]*c")
_PUNCT: Final = re.compile(r"[();<>|&]+")
_ASSIGN: Final = re.compile(r"([A-Za-z_][A-Za-z0-9_.-]*)=(.*)", re.DOTALL)


def _redact_script_line(line: str) -> str:
    lex = shlex.shlex(line, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    lex.commenters = ""
    tokens = list(lex)  # ValueError on unbalanced quotes
    cleaned = list(redact_flags(tokens))
    for index, token in enumerate(cleaned):
        match = _ASSIGN.fullmatch(token)
        if (
            match
            and not token.startswith("-")
            and is_sensitive_name(match.group(1))
            and match.group(2) != REDACTED
        ):
            cleaned[index] = f"{match.group(1)}={REDACTED}"
    if cleaned == tokens:
        return line
    return " ".join(t if _PUNCT.fullmatch(t) else _quote(t) for t in cleaned)


def _quote(token: str) -> str:
    """`shlex.quote`, leaving the "<redacted>" marker readable."""
    return shlex.quote(token.replace(REDACTED, "REDACTEDMARK")).replace("REDACTEDMARK", REDACTED)


def redact_script(script: str) -> str:
    """A `sh -c` script with credential flag values (and `NAME=value` assignments) redacted.

    The script is split like a shell would, line by line; a line that changes is re-joined with
    single spaces. If a line cannot be split (unbalanced quotes), the whole script is redacted.
    """
    try:
        return "\n".join(_redact_script_line(line) for line in script.split("\n"))
    except ValueError:
        return REDACTED


def _shell_scripts(items: list[str]) -> list[str]:
    """`items` with the script argument after a shell's `-c` redacted."""
    shell_seen = False
    out = list(items)
    for index, item in enumerate(items):
        if not shell_seen and item.rsplit("/", 1)[-1] in _SHELLS:
            shell_seen = True
        if index > 0 and _DASH_C.fullmatch(items[index - 1]) and (shell_seen or index == 1):
            out[index] = redact_script(out[index]) if out[index] != REDACTED else out[index]
    return out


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
                out[key] = _shell_scripts(list(redact_flags(child)))
            else:
                out[key] = scrub_credentials(child)
        return out
    if isinstance(value, list | tuple):
        return [_scrub_entry(scrub_credentials(item)) for item in value]
    return value
