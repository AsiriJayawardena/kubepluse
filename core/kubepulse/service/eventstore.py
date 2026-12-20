"""The Events store: Kubernetes Events kept past their TTL (data-formats §10; config.md "Events store";
api.md "Events").

It orchestrates; the rules live in small pure functions here (`observe`, `scrub_note`) and in
`store.events` (aggregation into episodes, idempotent counting).

**Leader only.** `EventStore.run` is the leader task `events-store`. It starts a list-and-watch
informer over `events.k8s.io/v1` Events in every namespace (`service.informer.Informer`: pages of
500, bookmarks, `410 Gone` relists, backoff with jitter) and writes what it receives. The API server
keeps an Event for an hour after its last update, so a new leader's first list picks up a hand-over;
counting is idempotent per Event object, so seeing an object again adds nothing.

**Path of one Event version**, on the informer thread:
1. `observe` parses it (`incidents.event_from_object`, the parser the incident engine uses), keeps
   only the §10 fields plus the `regarding` uid (a re-created object of the same name starts a new
   row), normalises times to whole seconds and scrubs the message (`scrub_note`); anything
   unparsable is dropped and counted;
2. `EventIngest.offer` drops a version that adds nothing to what this term already wrote or
   buffered (`deduped{stage="buffer"}`), coalesces it with a buffered version of the same object,
   or appends it. The buffer holds at most `max_buffer` objects; when it is full the informer
   thread waits up to `wait_seconds` (back-pressure on the watch), then drops the version
   (`dropped{reason="overflow"}`); a later relist brings it back while the API server has it.

The writer (event loop) takes batches of up to `batch_size` after a short linger and merges them on
a worker thread (`EventsBackend.merge_events`). A failed batch goes back to the front of the buffer
and is retried with backoff and jitter. Losing leadership stops the informer and empties the buffer.

**Privacy.** Only the §10 fields are kept, and `note` is scrubbed before it is buffered: credential
values and e-mail addresses become "<redacted>" (the redaction layer's `tokens` and `emails` masks,
with a fixed stand-in, plus credential-named keys after a separator such as `DB_PASSWORD=`); image
digests stay. Logs carry exception classes only, never messages.

**Readers** (blocking; call them off the event loop): `signal_rows` feeds the incident controller,
`rows_about` an analysis pack's E items, `prune` the daily retention job.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, Final, Protocol

from prometheus_client import Counter, Gauge

from kubepulse.incidents.model import format_time, parse_time
from kubepulse.incidents.rules import EVENT_RULES
from kubepulse.incidents.signals import event_from_object
from kubepulse.redaction import Redactor
from kubepulse.service.discovery import ApiResource
from kubepulse.service.informer import PERSISTENT_FAILURES, Informer
from kubepulse.service.kube import KubeClient, RetryPolicy
from kubepulse.service.settings import EventsConfig
from kubepulse.snapshot.formats import REDACTED
from kubepulse.store.events import (
    CONTROLLER_WIDTH,
    NOTE_LIMIT,
    REASON_WIDTH,
    REGARDING_WIDTH,
    TYPE_WIDTH,
    UID_WIDTH,
    EventObservation,
    MergeStats,
)

log = logging.getLogger(__name__)

__all__ = [
    "EVENTS_INFORMER_NAME",
    "EVENTS_RESOURCE",
    "SIGNAL_KINDS",
    "SIGNAL_REASONS",
    "EventIngest",
    "EventStore",
    "EventsBackend",
    "observe",
    "scrub_note",
]

EVENTS_RESOURCE: Final = ApiResource(
    "events.k8s.io", "v1", "events", "Event", True, frozenset({"list", "watch"})
)
EVENTS_INFORMER_NAME: Final = EVENTS_RESOURCE.name  # events.events.k8s.io
# The incident controller reads the reasons of the §9 Event reasons table, about Pods and Nodes.
SIGNAL_REASONS: Final = tuple(sorted({rule.reason for rule in EVENT_RULES}))
SIGNAL_KINDS: Final = (("", "Pod"), ("", "Node"))
MAX_SIGNAL_ROWS: Final = 10_000
ANALYSIS_ROWS: Final = 50  # read for an analysis pack (it keeps 10 E items)

BATCH_SIZE: Final = 500
LINGER: Final = 0.5
IDLE_WAKE: Final = 5.0
MAX_BUFFER: Final = 20_000
BACKPRESSURE_SECONDS: Final = 10.0
SEEN_LIMIT: Final = 50_000  # object versions written this term, remembered to skip relisted ones
ROWS_REFRESH: Final = 600.0
SCRUB_LIMIT: Final = 16_384  # characters of a message scanned; longer messages are cut first

# ---------------------------------------------------------------- self-metrics (api.md "Events")

EVENTS_INGESTED: Final = Counter(
    "kubepulse_core_events_ingested_total",
    "Kubernetes Event versions taken in by the Events store, by how they arrived (list or watch).",
    ["via"],
)
EVENTS_DEDUPED: Final = Counter(
    "kubepulse_core_events_deduped_total",
    "Event versions that added nothing: to what was buffered or written this term (buffer), or to "
    "the stored row (store).",
    ["stage"],
)
EVENTS_DROPPED: Final = Counter(
    "kubepulse_core_events_dropped_total",
    "Event versions not stored: unparsable (no reason, object or time) or overflow (buffer full).",
    ["reason"],
)
EVENTS_ROWS_WRITTEN: Final = Counter(
    "kubepulse_core_events_rows_written_total",
    "Event rows written by the Events store: insert (a new episode) or update.",
    ["op"],
)
EVENTS_STORED_ROWS: Final = Gauge(
    "kubepulse_core_events_stored_rows",
    "Rows in the Events store (counted at the start of each term, every 10 minutes and after "
    "retention, plus inserts in between).",
)
EVENTS_PRUNED: Final = Counter(
    "kubepulse_core_events_pruned_total",
    "Event rows deleted by the retention job (collection.events.retentionDays).",
)
EVENTS_BUFFER: Final = Gauge(
    "kubepulse_core_events_buffer",
    "Event objects waiting to be written.",
)
EVENTS_ERRORS: Final = Counter(
    "kubepulse_core_events_errors_total",
    "Events store failures by stage: store (a batch write), count (the row count), prune.",
    ["stage"],
)

# ---------------------------------------------------------------- scrubbing (data-formats §10)

_STORE_MASK: Final = ("tokens", "emails")
_CREDENTIAL_WORDS: Final = (
    r"password|passwd|pwd|secret|token|api[_-]?key|apikey|access[_-]?key|private[_-]?key|client[_-]?secret"
)
# A key that names a credential, also after a separator (`DB_PASSWORD`, `aws-secret-access-key`,
# `my.api.token`), then `=` or `:` with no space before it, then the value.
_NAMED_VALUE: Final = re.compile(
    r"(?i)((?<![A-Za-z0-9_.-])(?:[A-Za-z0-9]+[_.-])*(?:" + _CREDENTIAL_WORDS + r")(?:[_.-][A-Za-z0-9]+)*"
    r"[\"']?[:=][ \t]*[\"']?)((?![\"'{\[<])[^\s\"',;&<>{}\[\]]+)"
)
# URL query parameters that carry credentials (`?access_token=`, `&sig=`, `&key=`).
_QUERY_VALUE: Final = re.compile(
    r"(?i)([?&](?:[A-Za-z0-9]+[_.-])*(?:" + _CREDENTIAL_WORDS + r"|signature|sig|key|auth|credential)"
    r"(?:[_.-][A-Za-z0-9]+)*=)([^&\s\"'#<>]+)"
)
_DIGEST: Final = re.compile(r"\bsha(?:256|384|512):[0-9a-fA-F]{32,128}\b")
_DIGEST_SLOT: Final = re.compile("\x00(\\d+)\x00")
_STAND_IN: Final = re.compile(r"\b(?:TOKEN|EMAIL)_\d+\b")
_KEEP_VALUES: Final = frozenset({"<redacted>", "redacted", "null", "none", "true", "false"})


def _named(match: re.Match[str]) -> str:
    value = match.group(2)
    if value.lower() in _KEEP_VALUES:
        return match.group(0)
    return match.group(1) + REDACTED


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def scrub_note(text: str) -> str:
    """A message fit to store (data-formats §10): credentials and e-mail addresses become
    "<redacted>", image digests stay, at most NOTE_LIMIT characters."""
    if not text:
        return ""
    out = text[:SCRUB_LIMIT].replace("\x00", "")
    digests: list[str] = []

    def keep(match: re.Match[str]) -> str:
        digests.append(match.group(0))
        return f"\x00{len(digests) - 1}\x00"

    out = _DIGEST.sub(keep, out)
    out = _QUERY_VALUE.sub(lambda m: m.group(1) + REDACTED, out)
    out = _NAMED_VALUE.sub(_named, out)
    out = Redactor(_STORE_MASK).text(out)
    out = _STAND_IN.sub(REDACTED, out)
    out = _DIGEST_SLOT.sub(lambda m: digests[int(m.group(1))], out)
    return _cut(out, NOTE_LIMIT)


# ---------------------------------------------------------------- parsing


def _map(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _seconds(value: str | None) -> str | None:
    parsed = parse_time(value)
    return format_time(parsed) if parsed is not None else None


def observe(raw: Mapping[str, Any]) -> EventObservation | None:
    """The §10 view of one Event version, or None when it has no reason, object, time or identity."""
    record = event_from_object(raw)
    if record is None:
        return None
    last = _seconds(record.last_seen)
    first = _seconds(record.first_seen) or last
    if last is None or first is None:
        return None
    last = max(first, last)
    metadata = _map(raw.get("metadata"))
    uid = metadata.get("uid")
    if not isinstance(uid, str) or not uid:
        namespace, name = metadata.get("namespace"), metadata.get("name")
        if not isinstance(name, str) or not name:
            return None
        uid = f"{namespace or ''}/{name}"
    controller = record.reporting_controller or _map(raw.get("deprecatedSource")).get("component")
    return EventObservation(
        uid=uid[:UID_WIDTH],
        regarding=record.regarding[:REGARDING_WIDTH],
        reason=record.reason[:REASON_WIDTH],
        type=(record.type or "Normal")[:TYPE_WIDTH],
        reporting_controller=(controller if isinstance(controller, str) else "")[:CONTROLLER_WIDTH],
        note=scrub_note(record.message),
        count=max(1, record.count),
        first_seen=first,
        last_seen=last,
        regarding_uid=(record.regarding_uid or "")[:UID_WIDTH],
    )


# ---------------------------------------------------------------- the buffer (informer sink)


class _Stage:
    """Pages of a list: each Event is offered as it arrives; a commit marks the list complete."""

    def __init__(self, ingest: EventIngest) -> None:
        self._ingest = ingest

    def add_page(self, raw_objects: Iterable[Mapping[str, Any]]) -> None:
        for raw in raw_objects:
            self._ingest.offer(raw, via="list")

    def commit(self) -> None:
        self._ingest.listed = True
        self._ingest.failure = None


class EventIngest:
    """The informer sink and the bounded buffer between the informer thread and the writer.

    Keyed by Event object (uid), in arrival order: a newer version of a buffered object replaces it
    in place. `open` and `close` bracket a leader term; offers outside a term are ignored.
    """

    def __init__(
        self,
        *,
        max_buffer: int = MAX_BUFFER,
        wait_seconds: float = BACKPRESSURE_SECONDS,
        seen_limit: int = SEEN_LIMIT,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_buffer = max_buffer
        self.wait_seconds = wait_seconds
        self.seen_limit = seen_limit
        self.monotonic = monotonic
        self._cond = threading.Condition()
        self._buffer: OrderedDict[str, EventObservation] = OrderedDict()
        self._seen: OrderedDict[str, EventObservation] = OrderedDict()
        self._open = False
        self._waker: Callable[[], None] | None = None
        self.failure: str | None = None  # the informer's short list failure reason
        self.listed = False

    # ------------------------------------------------------------ term

    def is_open(self) -> bool:
        """True during a leader term (a plain read: callers that need it stable hold the lock)."""
        return self._open

    def open(self, waker: Callable[[], None] | None = None) -> None:
        with self._cond:
            self._open = True
            self._waker = waker
            self.listed = False
            self.failure = None

    def close(self) -> None:
        """End of a term: wake a waiting informer thread and drop everything held (the next leader
        lists again)."""
        with self._cond:
            self._open = False
            self._waker = None
            self._buffer.clear()
            self._seen.clear()
            self._cond.notify_all()
        EVENTS_BUFFER.set(0)

    # ------------------------------------------------------------ InformerSink

    def begin_replace(self, name: str) -> _Stage:
        return _Stage(self)

    def replace(self, name: str, raw_objects: Iterable[Mapping[str, Any]]) -> None:
        stage = self.begin_replace(name)
        stage.add_page(raw_objects)
        stage.commit()

    def apply(self, name: str, event_type: str, raw: Mapping[str, Any]) -> None:
        if event_type == "DELETED":  # the Event expired in the API server; its row stays
            return
        self.offer(raw, via="watch")

    def mark_failed(self, name: str, reason: str) -> None:
        self.failure = reason

    # ------------------------------------------------------------ the informer thread

    def offer(self, raw: Mapping[str, Any], *, via: str) -> bool:
        """Take one Event version in. True when it was buffered (or merged into a buffered one)."""
        if not self.is_open():
            return False
        try:
            obs = observe(raw)
        except Exception as exc:  # noqa: BLE001 - one odd Event must not make the informer relist
            log.warning("events store: an Event could not be read (%s)", exc.__class__.__name__)
            obs = None
        if obs is None:
            EVENTS_DROPPED.labels(reason="unparsable").inc()
            return False
        EVENTS_INGESTED.labels(via=via).inc()
        with self._cond:
            if not self.is_open():
                return False
            seen = self._seen.get(obs.uid)
            pending = self._buffer.get(obs.uid)
            if (seen is not None and seen.covers(obs)) or (pending is not None and pending.covers(obs)):
                EVENTS_DEDUPED.labels(stage="buffer").inc()
                return pending is not None
            if pending is not None:
                self._buffer[obs.uid] = pending.merged(obs)
                return True
            deadline = self.monotonic() + self.wait_seconds
            while self.is_open() and len(self._buffer) >= self.max_buffer:
                remaining = deadline - self.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(remaining)
            if not self.is_open():  # the term ended while the informer thread waited
                return False
            if len(self._buffer) >= self.max_buffer:
                EVENTS_DROPPED.labels(reason="overflow").inc()
                return False
            self._buffer[obs.uid] = obs
            size = len(self._buffer)
            waker = self._waker if size == 1 else None
        EVENTS_BUFFER.set(size)
        if waker is not None:
            waker()
        return True

    # ------------------------------------------------------------ the writer

    def pending(self) -> int:
        with self._cond:
            return len(self._buffer)

    def take(self, limit: int) -> list[EventObservation]:
        with self._cond:
            batch = [self._buffer.popitem(last=False)[1] for _ in range(min(limit, len(self._buffer)))]
            size = len(self._buffer)
            self._cond.notify_all()
        EVENTS_BUFFER.set(size)
        return batch

    def put_back(self, batch: Sequence[EventObservation]) -> None:
        """A failed write: the batch goes back to the front, merged with any newer version."""
        with self._cond:
            if not self._open:
                return
            for obs in reversed(batch):
                pending = self._buffer.get(obs.uid)
                if pending is not None:
                    self._buffer[obs.uid] = obs.merged(pending)
                else:
                    self._buffer[obs.uid] = obs
                    self._buffer.move_to_end(obs.uid, last=False)
            size = len(self._buffer)
        EVENTS_BUFFER.set(size)

    def written(self, batch: Sequence[EventObservation]) -> None:
        """Remember stored versions, so the same versions in a relist skip the store."""
        with self._cond:
            if not self._open:
                return
            for obs in batch:
                seen = self._seen.pop(obs.uid, None)
                self._seen[obs.uid] = obs if seen is None else seen.merged(obs)
            while len(self._seen) > self.seen_limit:
                self._seen.popitem(last=False)


# ---------------------------------------------------------------- the store side


class EventsBackend(Protocol):
    """What the Events store needs from the findings store (`store.repo.Store` satisfies it)."""

    def merge_events(self, observations: Sequence[EventObservation]) -> MergeStats: ...

    def event_rows_since(
        self, since: str, *, reasons: Sequence[str], kinds: Sequence[tuple[str, str]], limit: int
    ) -> list[dict[str, Any]]: ...

    def event_rows_about(self, keys: Sequence[str], *, since: str, limit: int) -> list[dict[str, Any]]: ...

    def prune_events(self, retention_days: int, *, now: datetime | None = None) -> int: ...

    def count_events(self) -> int: ...


class EventStore:
    """The Events store's service side. Built by `CoreService`; `run` is a leader task."""

    def __init__(
        self,
        config: EventsConfig,
        *,
        kube: KubeClient,
        store: EventsBackend,
        informer_kwargs: Mapping[str, Any] | None = None,
        batch_size: int = BATCH_SIZE,
        linger: float = LINGER,
        ingest: EventIngest | None = None,
        retry: RetryPolicy | None = None,
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.retention_days = config.retention_days
        self.kube = kube
        self.store = store
        self.informer_kwargs = dict(informer_kwargs or {})
        self.batch_size = batch_size
        self.linger = linger
        self.ingest = ingest or EventIngest()
        self.retry = retry or RetryPolicy(attempts=1_000_000, base_seconds=0.5, max_seconds=30.0)
        self.clock = clock
        self.monotonic = monotonic
        self.informer: Informer | None = None
        self.running = False
        self.rows: int | None = None
        self.last_write_at: float | None = None
        self.consecutive_failures = 0
        self._errors: dict[str, str] = {}

    # ------------------------------------------------------------ readers (blocking)

    def signal_rows(self, since: str) -> list[dict[str, Any]]:
        """The incident controller's `events` hook: rows of the §9 Event reasons about Pods and
        Nodes whose latest occurrence is at or after `since`, newest first. Each carries its
        `regarding_uid`, so an Event about a pod's predecessor of the same name is not a signal."""
        return self.store.event_rows_since(
            since, reasons=SIGNAL_REASONS, kinds=SIGNAL_KINDS, limit=MAX_SIGNAL_ROWS
        )

    def rows_about(self, keys: Sequence[str], since: str) -> list[dict[str, Any]]:
        """An analysis pack's Events: rows about these objects active since `since`, newest first."""
        unique = sorted({k for k in keys if k})
        if not unique:
            return []
        return self.store.event_rows_about(unique, since=since, limit=ANALYSIS_ROWS)

    def prune(self, *, now: datetime | None = None) -> int:
        """Retention (`collection.events.retentionDays`); the leader's daily retention job calls it."""
        try:
            removed = self.store.prune_events(self.retention_days, now=now)
        except Exception as exc:
            self._error("prune", exc)
            raise
        EVENTS_PRUNED.inc(removed)
        self._count_rows()
        return removed

    def _count_rows(self) -> None:
        try:
            self.rows = self.store.count_events()
        except Exception as exc:  # noqa: BLE001 - the gauge keeps its last value
            self._error("count", exc)
            log.warning("events store: counting rows failed (%s)", exc.__class__.__name__)
            return
        self._errors.pop("count", None)
        EVENTS_STORED_ROWS.set(self.rows)

    def _error(self, stage: str, exc: BaseException) -> None:
        EVENTS_ERRORS.labels(stage=stage).inc()
        self._errors[stage] = exc.__class__.__name__

    # ------------------------------------------------------------ /readyz

    @property
    def failing(self) -> bool:
        return self.consecutive_failures >= PERSISTENT_FAILURES

    def loop_problems(self) -> tuple[list[str], list[str]]:
        """(stopped, failing) names for `/readyz` `checks.loops`, while this replica leads."""
        stopped: list[str] = []
        failing: list[str] = []
        informer = self.informer
        if self.running and informer is not None:
            if not informer.alive:
                stopped.append(f"informer:{informer.name}")
            if informer.failures >= PERSISTENT_FAILURES:
                failing.append(f"informer:{informer.name}")
        if self.failing:
            failing.append("events")
        return stopped, failing

    def report(self) -> dict[str, Any]:
        """`checks.events` (api.md "Events"): read-only, never gates readiness."""
        informer = self.informer
        return {
            "running": self.running,
            "synced": bool(self.running and informer is not None and informer.synced.is_set()),
            "failure": self.ingest.failure,
            "buffer": self.ingest.pending(),
            "rows": self.rows,
            "last_write_at": (
                time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.last_write_at))
                if self.last_write_at is not None
                else None
            ),
            "consecutive_failures": self.consecutive_failures,
            "errors": dict(self._errors),
        }

    # ------------------------------------------------------------ leader task

    async def run(self) -> None:
        """Watch Events and write them until cancelled (leadership lost or shutdown)."""
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()

        def waker() -> None:
            with contextlib.suppress(RuntimeError):  # the loop is closing: the next leader lists again
                loop.call_soon_threadsafe(wake.set)

        informer = Informer(
            self.kube, EVENTS_RESOURCE, self.ingest, name=EVENTS_INFORMER_NAME, **self.informer_kwargs
        )
        self.ingest.open(waker)
        self.informer = informer
        self.running = True
        self.consecutive_failures = 0
        informer.start()
        next_count = 0.0
        try:
            while True:
                if self.monotonic() >= next_count:
                    await asyncio.to_thread(self._count_rows)
                    next_count = self.monotonic() + ROWS_REFRESH
                if not self.ingest.pending():
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(wake.wait(), timeout=IDLE_WAKE)
                    wake.clear()
                    if not self.ingest.pending():
                        continue
                    await asyncio.sleep(self.linger)
                batch = self.ingest.take(self.batch_size)
                if batch:
                    await self._write(batch)
        finally:
            self.running = False
            self.ingest.close()
            informer.stop()

    async def _write(self, batch: list[EventObservation]) -> None:
        write = asyncio.ensure_future(asyncio.to_thread(self.store.merge_events, batch))
        try:
            stats = await asyncio.shield(write)
        except asyncio.CancelledError:
            # Leadership lost mid-write. The thread cannot be stopped: let it finish. What it did
            # not store, the next leader's list brings back.
            with contextlib.suppress(Exception):
                await write
            raise
        except Exception as exc:  # noqa: BLE001 - keep the batch and retry
            self.ingest.put_back(batch)
            self.consecutive_failures += 1
            self._error("store", exc)
            delay = self.retry.delay(min(self.consecutive_failures, 6))
            log.warning(
                "events store: writing %d Events failed (%s); retrying in %.1fs",
                len(batch),
                exc.__class__.__name__,
                delay,
            )
            await asyncio.sleep(delay)
            return
        self.consecutive_failures = 0
        self._errors.pop("store", None)
        self.ingest.written(batch)
        self.last_write_at = self.clock()
        if stats.inserted:
            EVENTS_ROWS_WRITTEN.labels(op="insert").inc(stats.inserted)
            if self.rows is not None:
                self.rows += stats.inserted
                EVENTS_STORED_ROWS.set(self.rows)
        if stats.updated:
            EVENTS_ROWS_WRITTEN.labels(op="update").inc(stats.updated)
        if stats.unchanged:
            EVENTS_DEDUPED.labels(stage="store").inc(stats.unchanged)

    def close(self) -> None:
        """Stop the informer (shutdown, after the leader task has ended)."""
        self.ingest.close()
        informer = self.informer
        if informer is not None:
            informer.stop()
