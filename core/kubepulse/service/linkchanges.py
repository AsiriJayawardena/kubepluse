"""The incident loop's change records for linking (data-formats §9, "Change records for linking").

Linking (`incidents.links.link`) reads only the change records whose `ts` falls within
`changeLookbackMinutes` before an incident's open (or re-open) time. One leader term therefore keeps
those records in memory and reads only what was inserted since its previous read, instead of reading
everything since the oldest open incident every 15 s (review 2026-12-18, M1):

- **Windows:** `[t - lookback, t]` for every open time `t` of an incident the engine holds (open, or
  resolved within the re-open window), plus `[now - lookback, ...)` with no upper bound, for incidents
  that open later and for records whose `ts` is ahead of core's clock. Nothing older than 24 hours.
- **Incremental reads** go by the store's insert order (`seq`), never by `ts`: a record's `ts` comes
  from managedFields and can be older than its insert. A new record is kept when its `ts` falls in a
  window, whatever its insert time.
- **Full reads** (every window, by `ts`) at the term's first refresh, every `FULL_READ_INTERVAL`, and
  when the store's highest `seq` went back. A previous leader that had not stopped yet can commit a
  record out of insert order (Postgres sequences are not commit order); a full read finds it.
- Only the fields linking reads are kept (`Store.change_heads_*`: never the diff), at most
  `MAX_RECORDS` records, the oldest by `ts` dropped first. Records outside every window are dropped
  at each refresh. Links already made are kept by the engine (and in `linked_changes` across terms).

Blocking (store reads): call it on the incident loop's worker thread only. Not thread-safe.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any, Final, Protocol

from kubepulse.incidents.links import ChangeView, view
from kubepulse.incidents.model import format_time
from kubepulse.store.repo import ChangeHeads

__all__ = [
    "FULL_READ_INTERVAL",
    "MAX_AGE",
    "MAX_RECORDS",
    "ChangeHeadStore",
    "LinkChanges",
    "Window",
    "inside",
    "windows",
]

FULL_READ_INTERVAL: Final = timedelta(minutes=5)
MAX_AGE: Final = timedelta(hours=24)  # never older than this, whatever an incident's age
MAX_RECORDS: Final = 20_000
PAGE_ROWS: Final = 2_000

Window = tuple[datetime, datetime | None]  # inclusive; None: no upper bound


class ChangeHeadStore(Protocol):
    """The store reads the cache uses (`store.repo.Store`)."""

    def max_change_seq(self) -> int: ...

    def change_heads_since(self, seq: int, *, limit: int) -> ChangeHeads: ...

    def change_heads_between(
        self, from_ts: str, to_ts: str | None, *, limit: int, after: tuple[str, int] | None = None
    ) -> tuple[list[dict[str, Any]], tuple[str, int] | None]: ...


def windows(now: datetime, open_times: Iterable[datetime], lookback: timedelta) -> list[Window]:
    """The windows whose records linking may read, merged and sorted by start (module docstring)."""
    floor = now - MAX_AGE
    spans: list[Window] = [(max(t - lookback, floor), t) for t in open_times if t >= floor]
    spans.append((max(now - lookback, floor), None))
    spans.sort(key=lambda span: span[0])
    merged: list[Window] = []
    for lo, hi in spans:
        if merged:
            last_lo, last_hi = merged[-1]
            if last_hi is None or lo <= last_hi:
                merged[-1] = (last_lo, None if hi is None or last_hi is None else max(hi, last_hi))
                continue
        merged.append((lo, hi))
    return merged


def inside(ts: datetime, spans: Sequence[Window]) -> bool:
    return any(lo <= ts and (hi is None or ts <= hi) for lo, hi in spans)


def _newest(records: dict[str, ChangeView], keep: int) -> dict[str, ChangeView]:
    ordered = sorted(records.values(), key=lambda v: (v.ts, v.id), reverse=True)[:keep]
    return {v.id: v for v in ordered}


class LinkChanges:
    """One leader term's change records for linking (module docstring)."""

    def __init__(
        self,
        lookback: timedelta,
        *,
        page: int = PAGE_ROWS,
        max_records: int = MAX_RECORDS,
        full_every: timedelta = FULL_READ_INTERVAL,
    ) -> None:
        self.lookback = lookback
        self.page = page
        self.max_records = max_records
        self.full_every = full_every
        self._views: dict[str, ChangeView] = {}
        self._cursor: int | None = None  # the insert sequence number read up to; None before a read
        self._full_at: datetime | None = None
        self.rows_read = 0  # rows the last refresh read from the store
        self.full_reads = 0  # full reads this term
        self.dropped = 0  # records dropped by the cap this term

    def __len__(self) -> int:
        return len(self._views)

    def refresh(
        self, store: ChangeHeadStore, now: datetime, open_times: Iterable[datetime]
    ) -> list[ChangeView]:
        """Bring the records up to date for an evaluation at `now` and return them (any order).

        `open_times` are those of the incidents the engine holds before that evaluation
        (`IncidentEngine.open_times`). A store error propagates; the cache is then unchanged except
        for what was already read, and the next refresh goes on from there."""
        spans = windows(now, open_times, self.lookback)
        self.rows_read = 0
        due = self._full_at is None or now - self._full_at >= self.full_every
        if self._cursor is None or due or not self._read_new(store, spans):
            self._read_all(store, spans, now)
        self._trim(spans)
        return list(self._views.values())

    def _read_all(self, store: ChangeHeadStore, spans: Sequence[Window], now: datetime) -> None:
        top = store.max_change_seq()  # before the windows: a record inserted meanwhile is read twice
        fresh: dict[str, ChangeView] = {}
        for lo, hi in spans:
            after: tuple[str, int] | None = None
            while True:
                items, after = store.change_heads_between(
                    format_time(lo), format_time(hi) if hi is not None else None, limit=self.page, after=after
                )
                self.rows_read += len(items)
                for item in items:
                    record = view(item)
                    if record is not None:
                        fresh[record.id] = record
                if len(fresh) > 2 * self.max_records:  # bound memory while reading a huge window
                    self.dropped += len(fresh) - self.max_records
                    fresh = _newest(fresh, self.max_records)
                if after is None:
                    break
        self._views = fresh
        self._cursor = top
        self._full_at = now
        self.full_reads += 1

    def _read_new(self, store: ChangeHeadStore, spans: Sequence[Window]) -> bool:
        """Read what was inserted since the last read; False when the highest seq went back."""
        assert self._cursor is not None  # noqa: S101 - only after a full read
        while True:
            heads = store.change_heads_since(self._cursor, limit=self.page)
            if heads.top < self._cursor:
                return False
            self.rows_read += len(heads.items)
            for item in heads.items:
                record = view(item)
                if record is not None and inside(record.ts, spans):
                    self._views[record.id] = record
            self._cursor = heads.last
            if len(heads.items) < self.page:
                return True

    def _trim(self, spans: Sequence[Window]) -> None:
        if any(not inside(v.ts, spans) for v in self._views.values()):
            self._views = {k: v for k, v in self._views.items() if inside(v.ts, spans)}
        if len(self._views) > self.max_records:
            self.dropped += len(self._views) - self.max_records
            self._views = _newest(self._views, self.max_records)
