"""The verdict about a change (data-formats §11, "Verification"). Pure.

A change works when every signal is `met` for `hold_s`. It is undone early when a signal that may not
fail (`Reading.breaks_after`) is not met for that long. When the time is nearly over, a verdict is given
in any case, because the fixer undoes a change that nobody has judged.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final, Literal

from kubepulse.fixer.model import format_time, parse_time
from kubepulse.fixes.record import seconds_between
from kubepulse.fixes.verify import Reading

Verdict = Literal["works", "does_not_work", "cannot_tell", "partly_works"]

# The verdict is given this long before the fixer would undo the change. Their clocks may differ a little.
MARGIN_S: Final = 20.0
MAX_DETAIL: Final = 1024  # crds.md


@dataclass(frozen=True)
class Judgement:
    signals: tuple[dict[str, Any], ...]  # as in the record
    verdict: Verdict | None = None
    detail: str = ""


def judge(
    now_seen: Sequence[Reading],
    before: Sequence[Mapping[str, Any]],
    *,
    hold_s: int,
    undo_at: str,
    now: str,
    watched_since: str,
    partly: bool = False,
) -> Judgement:
    """The verdict, when there is one, and the signals as the record keeps them.

    `before` are the signals of the record. A result holds since it was seen first, but never since
    earlier than `watched_since`: before that nobody looked.
    """
    known = {s["name"]: s for s in before}
    signals = []
    for reading in now_seen:
        old = known.get(reading.name)
        since = now
        if old is not None and old["result"] == reading.result:
            since = max(str(old["since"]), watched_since)
        signals.append(
            {
                "name": reading.name,
                "label": reading.label,
                "source": reading.source,
                "result": reading.result,
                "before": reading.before,
                "target": reading.target,
                "value": reading.value,
                "since": since,
            }
        )
    lasted = [seconds_between(str(s["since"]), now) for s in signals]
    verdict, detail = _verdict(list(zip(now_seen, lasted, strict=True)), hold_s, undo_at, now, partly)
    return Judgement(tuple(signals), verdict, detail[:MAX_DETAIL])


def _verdict(
    held: Sequence[tuple[Reading, float]], hold_s: int, undo_at: str, now: str, partly: bool
) -> tuple[Verdict | None, str]:
    wrong = [r for r, _ in held if r.result == "not_met"]
    absent = [r for r, _ in held if r.result == "missing"]
    shortest = min((s for _, s in held), default=0.0)
    if not wrong and not absent and shortest >= hold_s:
        return "works", f"Every signal was good for {hold_s} seconds." if hold_s else "Every signal is good."
    for reading, lasted in held:
        limit = reading.breaks_after
        if reading.result == "not_met" and limit is not None and lasted >= limit:
            return "does_not_work", reading.why + (f" That lasted {limit:.0f} seconds." if limit else "")
    if seconds_between(now, undo_at) > MARGIN_S:
        return None, ""
    if partly:
        return (
            "partly_works",
            f"More pods work than before, but not all. {wrong[0].why if wrong else ''}".strip(),
        )
    if wrong:
        return "does_not_work", f"The time is over. {wrong[0].why}"
    if absent:
        return "cannot_tell", f"The time is over. {absent[0].why}"
    since = parse_time(now) - timedelta(seconds=shortest)
    return (
        "cannot_tell",
        f"The time is over. Every signal is good, but only since {format_time(since)}, "
        f"and it takes {hold_s} seconds to be sure.",
    )
