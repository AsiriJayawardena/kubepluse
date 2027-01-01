"""What a container logged last before it restarted (data-formats §9, `last_logs`; ADR-0014). Pure.

The node agent reports it in `NodeReport.status.logTemplates.beforeRestart` (crds.md): masked patterns,
never raw lines. The text still comes from an application, and so perhaps from that application's users.
It is the least trusted text of an incident: it is bounded and cleaned here, kept as data, and no rule
reads it. `for_model` makes it ready for a question to a model (§9, "Log patterns in a question").
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, Final

from kubepulse.incidents.model import MAX_LOG_TEXT, LastLog, parse_time

MAX_RESTARTS: Final = 20  # of one report (crds.md)
MAX_LOGS: Final = 5  # of one incident
# A `<` that starts none of the masks the agent writes (agent-protocol.md, "Log templates (Drain)").
_NOT_A_MASK: Final = re.compile(r"<(?!(?:\*|IP|MAC|HOST|UUID|EMAIL|TOKEN|NUM|ID)>)")
_LAST_WORD: Final = re.compile(r"[^\s\"',;(){}\[\]]+$")


def last_logs_from_report(report: Mapping[str, Any]) -> list[LastLog]:
    """The restarts that one NodeReport object lists. Anything malformed is left out."""
    node = (report.get("metadata") or {}).get("name")
    section = (report.get("status") or {}).get("logTemplates")
    entries = section.get("beforeRestart") if isinstance(section, Mapping) else None
    out = []
    for raw in entries[:MAX_RESTARTS] if isinstance(entries, list) else ():
        namespace, name = (raw.get("namespace"), raw.get("pod")) if isinstance(raw, Mapping) else (None, None)
        if isinstance(namespace, str) and namespace and isinstance(name, str) and name:
            entry = LastLog.from_dict(raw, pod=f"/Pod/{namespace}/{name}", node=str(node) if node else None)
            if entry is not None:
                out.append(entry)
    return out


def merge_last_logs(
    known: Sequence[LastLog], reported: Iterable[LastLog], *, pods: Collection[str], since: datetime
) -> tuple[LastLog, ...]:
    """The logs an incident keeps: those of its own `pods` that restarted at `since` or later, newest first.
    The same patterns from the same container are one entry, the first one seen, so a crash loop that always
    says the same changes nothing."""
    out = list(known)
    for entry in sorted(reported, key=lambda e: (e.at, e.pod, e.container)):
        at = parse_time(entry.at)
        if entry.pod not in pods or at is None or at < since:
            continue
        if not any(k.container == entry.container and k.lines == entry.lines for k in out):
            out.append(entry)
    out.sort(key=lambda e: (e.pod, e.container))
    out.sort(key=lambda e: e.at, reverse=True)
    return tuple(out[:MAX_LOGS])


def for_model(text: str) -> str:
    """Log text that a question to a model may hold, once the redactor has seen it. It cannot open or close
    a block, whatever it says: only the masks of the agent keep their `<`. The last word of a text that was
    cut is left out, because the redactor would not recognise half an address."""
    if len(text) >= MAX_LOG_TEXT:
        text = _LAST_WORD.sub("", text).rstrip()
    return _NOT_A_MASK.sub("&lt;", text)


def describe(entry: LastLog) -> str:
    """The `source` of an item: which log it is, without its text."""
    return f"last log of {entry.container} in {entry.pod} at {entry.at}"
