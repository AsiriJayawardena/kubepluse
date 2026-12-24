"""Snapshots of the cluster cache, kept on the core PVC (data-formats §1; config `core.snapshots`).

Layout under the data directory: `snapshots/<id>/{meta.json,objects.jsonl,nodefacts.jsonl}`, with
one metadata row per snapshot in the store. After each new snapshot only the newest
`core.snapshots.keep` are kept: older rows are deleted and their directories removed.

Triggers: `scheduled` (every `core.snapshots.intervalMinutes`, leader only), `assessment` (before
every UpgradeAssessment run) and `on_demand`.

Writing streams the cache (`ClusterCache.write_snapshot`): a write needs one object plus the sort
keys of transient memory, whatever the cluster's size, and a snapshot directory appears complete or
not at all. A write in progress lives in `snapshots/.partial-*`; one that a stopped process left
behind is removed by the next write once it is older than `PARTIAL_MAX_AGE_SECONDS`.
`write` (the scheduled trigger) keeps nothing afterwards; `take` also returns the Snapshot, whose
reduced objects the assessment's analysis reads.
"""

from __future__ import annotations

import logging
import shutil
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Final

from kubepulse.service.cache import ClusterCache, WrittenSnapshot
from kubepulse.service.metrics import SNAPSHOTS
from kubepulse.snapshot.model import Snapshot
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.stream import remove_partials
from kubepulse.store.repo import Store

log = logging.getLogger(__name__)

SNAPSHOTS_DIR: Final = "snapshots"
# A write takes about a minute at 5,000 nodes and 150,000 pods; an hour-old partial is abandoned.
PARTIAL_MAX_AGE_SECONDS: Final = 3600.0


class SnapshotNotFoundError(LookupError):
    pass


class Snapshotter:
    def __init__(
        self,
        cache: ClusterCache,
        store: Store,
        data_dir: Path,
        *,
        keep: int,
        context: str | None,
        excluded: Iterable[str] = (),
    ) -> None:
        self.cache = cache
        self.store = store
        self.root = (data_dir / SNAPSHOTS_DIR).resolve()
        self.keep = keep
        self.context = context
        self.excluded = tuple(excluded)
        self._lock = threading.Lock()

    def _dir(self, relative: str) -> Path:
        path = (self.root.parent / relative).resolve()
        if path.parent != self.root:
            raise SnapshotNotFoundError("snapshot path outside the snapshot directory")
        return path

    def take(self, trigger: str) -> Snapshot:
        """Write a snapshot of the cache, record it, prune old ones, and return it. Blocking."""
        snapshot = self._write(trigger, keep=True).snapshot
        if snapshot is None:  # pragma: no cover - keep=True always returns it
            raise RuntimeError("the snapshot was not kept")
        return snapshot

    def write(self, trigger: str) -> dict[str, Any]:
        """`take` without holding the snapshot afterwards (scheduled snapshots). Returns meta.json."""
        return self._write(trigger, keep=False).meta

    def _write(self, trigger: str, *, keep: bool) -> WrittenSnapshot:
        with self._lock:
            try:
                remove_partials(self.root, older_than=PARTIAL_MAX_AGE_SECONDS)
                written = self.cache.write_snapshot(
                    self.root, context=self.context, excluded_resources=self.excluded, keep=keep
                )
                relative = f"{SNAPSHOTS_DIR}/{written.id}"
                self._dir(relative)
                self.store.add_snapshot(
                    written.meta, trigger=trigger, path=relative, nodefacts_count=written.nodefacts
                )
                for old in self.store.prune_snapshots(self.keep, protect=[written.id]):
                    try:
                        shutil.rmtree(self._dir(old), ignore_errors=True)
                    except SnapshotNotFoundError:
                        log.warning("snapshot retention: skipped a path outside the snapshot directory")
            except Exception:
                SNAPSHOTS.labels(trigger=trigger, result="error").inc()
                raise
        SNAPSHOTS.labels(trigger=trigger, result="ok").inc()
        log.info("snapshot %s written (%s, %d objects)", written.id, trigger, written.objects)
        return written

    def load(self, snapshot_id: str) -> Snapshot:
        """Load a recorded snapshot from disk. Raises SnapshotNotFoundError."""
        found = self.store.get_snapshot(snapshot_id)
        if found is None:
            raise SnapshotNotFoundError(snapshot_id)
        path = self._dir(found[1])
        if not path.is_dir():
            raise SnapshotNotFoundError(snapshot_id)
        return load_snapshot(path)
