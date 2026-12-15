"""The change journal's recorder (core-service skill, "Change journal"; data-formats §8).

It orchestrates library calls only: `changes.record.build_record` decides what a change is and what
its record says; `store.add_changes` persists; the broadcaster notifies.

Every replica listens to the cluster cache and builds records on the informer thread (events of a
resource's first list are the baseline and produce nothing). Only the leader writes:

- `run` is a leader task. It writes the buffer in batches of up to `batch_size`, after a short
  linger so a burst (a Helm upgrade touching hundreds of objects) goes out in a few transactions.
  A failed batch returns to the front of the buffer and is retried with backoff and jitter; records
  are never dropped while the buffer is below `max_buffer` (overflow is counted in
  `kubepulse_core_change_errors_total{stage="overflow"}`).
- A follower keeps the records of the last `follower_window` seconds. When it becomes leader it
  writes them too, so changes made during a leader hand-over are not lost; ids are deterministic,
  so records the old leader already stored are skipped and not announced twice.
- Each new record whose actor is `user` or `unknown` (deletes name no manager) is announced as SSE
  `change.recorded` with ids, names and classes only, never the diff.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from typing import Any, Final

from kubepulse.changes.record import ChangePolicy, ChangeRecord, Op, build_record
from kubepulse.service.cache import CacheEvent
from kubepulse.service.kube import RetryPolicy
from kubepulse.service.metrics import CHANGE_BUFFER, CHANGE_ERRORS, CHANGES_RECORDED
from kubepulse.service.settings import ChangesConfig
from kubepulse.snapshot.formats import utc_now
from kubepulse.store.repo import Store

log = logging.getLogger(__name__)

Publish = Callable[[str, Mapping[str, Any]], None]

OP_BY_EVENT: Final[dict[str, Op]] = {"ADDED": "create", "MODIFIED": "update", "DELETED": "delete"}
ANNOUNCED_ACTORS: Final = frozenset({"user", "unknown"})
FOLLOWER_WINDOW: Final = 120.0  # > Lease duration (15 s) plus the time to notice the loss
BATCH_SIZE: Final = 500
LINGER: Final = 0.2
IDLE_WAKE: Final = 5.0
MAX_BUFFER: Final = 100_000


def sse_payload(doc: Mapping[str, Any]) -> dict[str, Any]:
    """`change.recorded` data: ids, names and classes only (events.py: never specs or diffs)."""
    return {
        "id": doc["id"],
        "ts": doc["ts"],
        "object": doc["object"],
        "op": doc["op"],
        "actor": doc["actor"],
        "manager": doc.get("manager"),
        "category": doc["category"],
    }


class ChangeRecorder:
    def __init__(
        self,
        *,
        store: Store,
        publish: Publish,
        config: ChangesConfig,
        clock: Callable[[], str] = utc_now,
        follower_window: float = FOLLOWER_WINDOW,
        batch_size: int = BATCH_SIZE,
        linger: float = LINGER,
        max_buffer: int = MAX_BUFFER,
        retry: RetryPolicy | None = None,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.store = store
        self.publish = publish
        self.enabled = config.enabled
        self.retention_days = config.retention_days
        self.policy = ChangePolicy.from_config(config.ignore_annotations, config.controller_managers)
        self.clock = clock
        self.monotonic = monotonic
        self.follower_window = follower_window
        self.batch_size = batch_size
        self.linger = linger
        self.max_buffer = max_buffer
        self.retry = retry or RetryPolicy(attempts=1_000_000, base_seconds=0.5, max_seconds=30.0)
        self._lock = threading.Lock()
        self._buffer: deque[tuple[float, ChangeRecord]] = deque()
        self._leading = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._wake: asyncio.Event | None = None

    # ------------------------------------------------------------ every replica (informer threads)

    def on_cache_event(self, event: CacheEvent) -> None:
        """Cache listener: build the record (if any) and hand it to the writer."""
        if not self.enabled or event.initial:
            return
        op = OP_BY_EVENT.get(event.type)
        if op is None:
            return
        try:
            record = build_record(
                op,
                event.old if op != "create" else None,
                event.obj if op != "delete" else None,
                policy=self.policy,
                observed_at=self.clock(),
                old_digests=event.old_digests,
                new_digests=event.digests,
            )
        except Exception as exc:  # noqa: BLE001 - one bad object must not stop the informer thread
            CHANGE_ERRORS.labels(stage="build").inc()
            # Resource name and exception class only: never object content.
            log.warning(
                "change journal: no record for a %s event (%s)", event.resource, exc.__class__.__name__
            )
            return
        if record is not None:
            self.append(record)

    def append(self, record: ChangeRecord) -> None:
        now = self.monotonic()
        with self._lock:
            self._buffer.append((now, record))
            if not self._leading:
                self._trim(now)
            overflow = len(self._buffer) - self.max_buffer
            for _ in range(max(0, overflow)):
                self._buffer.popleft()
            size = len(self._buffer)
            loop, wake = self._loop, self._wake
        if overflow > 0:
            CHANGE_ERRORS.labels(stage="overflow").inc(overflow)
        CHANGE_BUFFER.set(size)
        if loop is not None and wake is not None:
            with contextlib.suppress(RuntimeError):  # the loop is closing: the next leader writes
                loop.call_soon_threadsafe(wake.set)

    def _trim(self, now: float) -> None:
        """Follower: keep only the last `follower_window` seconds. Caller holds the lock."""
        cutoff = now - self.follower_window
        while self._buffer and self._buffer[0][0] < cutoff:
            self._buffer.popleft()

    def pending(self) -> int:
        with self._lock:
            return len(self._buffer)

    @property
    def leading(self) -> bool:
        with self._lock:
            return self._leading

    # ------------------------------------------------------------ the leader's writer

    def _take(self) -> list[tuple[float, ChangeRecord]]:
        with self._lock:
            count = min(self.batch_size, len(self._buffer))
            return [self._buffer.popleft() for _ in range(count)]

    def _put_back(self, batch: list[tuple[float, ChangeRecord]]) -> None:
        with self._lock:
            self._buffer.extendleft(reversed(batch))

    async def run(self) -> None:
        """Write and announce records until cancelled (leadership lost or shutdown)."""
        loop = asyncio.get_running_loop()
        wake = asyncio.Event()
        with self._lock:
            self._leading = True
            self._loop = loop
            self._wake = wake
        failures = 0
        try:
            while True:
                if not self.pending():
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(wake.wait(), timeout=IDLE_WAKE)
                    wake.clear()
                    await asyncio.sleep(self.linger)
                batch = self._take()
                if not batch:
                    continue
                documents = [{**r.document(), "uid": r.uid} for _, r in batch]
                write = asyncio.ensure_future(asyncio.to_thread(self.store.add_changes, documents))
                try:
                    inserted = await asyncio.shield(write)
                except asyncio.CancelledError:
                    # Leadership lost mid-write. The thread cannot be stopped: wait for it so
                    # what it stored is announced; if it failed, keep the batch for the next term.
                    try:
                        inserted = await write
                    except BaseException:  # noqa: BLE001 - the cancellation below is re-raised
                        self._put_back(batch)
                    else:
                        self._announce(inserted)
                    raise
                except Exception as exc:  # noqa: BLE001 - keep the records and retry
                    self._put_back(batch)
                    failures += 1
                    CHANGE_ERRORS.labels(stage="store").inc()
                    delay = self.retry.delay(min(failures, 6))
                    log.warning(
                        "change journal: writing %d records failed (%s); retrying in %.1fs",
                        len(batch),
                        exc.__class__.__name__,
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue
                failures = 0
                self._announce(inserted)
        finally:
            with self._lock:
                # Only the run that set the state may reset it (a newer term owns it otherwise).
                if self._wake is wake:
                    self._leading = False
                    self._loop = None
                    self._wake = None
                    self._trim(self.monotonic())

    def _announce(self, inserted: list[dict[str, Any]]) -> None:
        CHANGE_BUFFER.set(self.pending())
        for doc in inserted:
            CHANGES_RECORDED.labels(op=doc["op"], actor=doc["actor"]).inc()
            if doc["actor"] in ANNOUNCED_ACTORS:
                self.publish("change.recorded", sse_payload(doc))

    def prune(self) -> int:
        """Retention (`core.changes.retentionDays`); the leader's daily retention job calls it."""
        return self.store.prune_changes(self.retention_days)
