"""How core watches one change that the fixer made (data-formats §11, "Verification").

Before the approval is sent, `baseline` says how things are then. After the write `look` reads the signals
every 10 seconds, or more seldom when that takes long: in a big cluster an analysis takes seconds.

Core can be stopped, or lose the leader's Lease, at any time. What it saw then is in the store, but nobody
knows what happened until somebody looks again. So every signal has to hold anew from that moment.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from kubepulse.fixer.model import format_time
from kubepulse.fixes import verify
from kubepulse.fixes.record import approved, seconds_between
from kubepulse.fixes.scene import Cluster, Risk, collect, subject_of
from kubepulse.fixes.verdict import MARGIN_S
from kubepulse.fixes.verify import Reading, Scene, Subject
from kubepulse.kb.loader import KnowledgeBase
from kubepulse.service.probereports import max_age_seconds
from kubepulse.service.settings import Settings
from kubepulse.snapshot.model import Snapshot
from kubepulse.store.fixes import StoredFix
from kubepulse.store.repo import Store

log = logging.getLogger(__name__)

EVERY_S: Final = 10.0
SHARE: Final = 5  # the pause after a look is at least this many times as long as the look
MISSED: Final = 3  # after so many looks left out, nobody can say what happened meanwhile


@dataclass(frozen=True)
class Found:
    readings: tuple[Reading, ...]
    since: str  # this process has looked regularly since then
    helped: bool  # more pods work than before the change, but not all


@dataclass(frozen=True)
class _Last:
    since: str
    at: float  # on the monotonic clock
    every: float
    in_the_end: bool  # it was late enough for the verdict that is given in any case


class Watcher:
    def __init__(
        self,
        *,
        settings: Settings,
        store: Store,
        cluster: Cluster,
        snapshot: Callable[[], Snapshot],
        kb: Callable[[], KnowledgeBase],
        readable: Callable[[], bool],
        clock: Callable[[], datetime],
        monotonic: Callable[[], float],
    ) -> None:
        """`readable`: the cluster cache is complete and shows the present."""
        self.settings = settings
        self._store = store
        self._cluster = cluster
        self._snapshot = snapshot
        self._kb = kb
        self._readable = readable
        self._clock = clock
        self._monotonic = monotonic
        self._last: dict[str, _Last] = {}

    def forget_all_but(self, watched: Iterable[str]) -> None:
        kept = set(watched)
        self._last = {fix_id: last for fix_id, last in self._last.items() if fix_id in kept}

    def baseline(self, fix: StoredFix) -> Mapping[str, Any] | None:
        """How things are before the change. None when that cannot be said now: the approval then stays
        here until it can, or runs out."""
        chosen, trigger = approved(fix.document), fix.document["trigger"]
        if chosen is None:
            return None
        incident = self._store.get_incident(trigger["id"]) if trigger["type"] == "incident" else None
        if incident is None and trigger["type"] == "incident":
            return None
        scene = self._scene(fix, chosen, subject_of(chosen, incident))
        return None if scene is None else verify.baseline(fix.document, chosen, scene)

    def look(self, fix: StoredFix) -> Found | None:
        """The signals now, or None when it is not time for a look."""
        fix_id, base = str(fix.document["id"]), fix.baseline
        chosen, watched = approved(fix.document), fix.document["verification"]
        if chosen is None or watched is None or base is None:
            return None
        wall, now, last = format_time(self._clock()), self._monotonic(), self._last.get(fix_id)
        in_the_end = seconds_between(wall, watched["undo_at"]) <= MARGIN_S
        if last is not None and now - last.at < last.every and (last.in_the_end or not in_the_end):
            return None
        scene = self._scene(fix, chosen, verify.remembered(base))
        every = max(EVERY_S, SHARE * (self._monotonic() - now))
        since = wall if last is None or now - last.at > MISSED * last.every else last.since
        self._last[fix_id] = _Last(since, now, every, in_the_end)
        open_after = timedelta(seconds=self.settings.incidents.open_after_seconds)
        return Found(
            tuple(verify.readings(chosen, base, scene, open_after=open_after)),
            since,
            verify.helped(chosen, base, scene),
        )

    def _scene(self, fix: StoredFix, chosen: Mapping[str, Any], subject: Subject) -> Scene | None:
        """What the cluster cache shows. None when it is out of date or cannot be read: then every signal
        is missing, and none is met."""
        if not self._readable():
            return None
        trigger, agent = fix.document["trigger"], self.settings.agent
        try:
            finding = self._store.get_finding(trigger["id"]) if trigger["type"] == "finding" else None
            entry = None if finding is None else self._kb().by_id().get(str(finding["kb_id"]))
            return collect(
                self._cluster,
                chosen,
                subject,
                None if finding is None else Risk(finding, entry),
                snapshot=self._snapshot,
                now=self._clock(),
                report_age_s=max_age_seconds(agent.report_seconds, agent.heartbeat_seconds),
            )
        except Exception as exc:  # noqa: BLE001 - one strange object must not stop the watch
            log.warning("fix %s: the signals cannot be read (%s)", fix.document["id"], exc.__class__.__name__)
            return None
