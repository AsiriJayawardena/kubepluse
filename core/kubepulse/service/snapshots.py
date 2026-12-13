"""Snapshots of the cluster cache, kept on the core PVC (data-formats §1; config `core.snapshots`).

Layout under the data directory: `snapshots/<id>/{meta.json,objects.jsonl,nodefacts.jsonl}`, with
one metadata row per snapshot in the store. After each new snapshot only the newest
`core.snapshots.keep` are kept: older rows are deleted and their directories removed.

Triggers: `scheduled` (every `core.snapshots.intervalMinutes`, leader only), `assessment` (before
every UpgradeAssessment run) and `on_demand`.
"""

from __future__ import annotations

import logging
import shutil
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Final

from kubepulse.service.cache import ClusterCache, write_cache_snapshot
from kubepulse.service.metrics import SNAPSHOTS
from kubepulse.snapshot.model import Snapshot
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.store.repo import Store

log = logging.getLogger(__name__)

SNAPSHOTS_DIR: Final = "snapshots"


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
        """Build a snapshot from the cache, write it, record it and prune old ones. Blocking."""
        with self._lock:
            try:
                snapshot = self.cache.build_snapshot(context=self.context, excluded_resources=self.excluded)
                relative = f"{SNAPSHOTS_DIR}/{snapshot.id}"
                out = self._dir(relative)
                meta = write_cache_snapshot(snapshot, out, context=self.context)
                self.store.add_snapshot(
                    meta, trigger=trigger, path=relative, nodefacts_count=len(snapshot.nodefacts)
                )
                for old in self.store.prune_snapshots(self.keep, protect=[snapshot.id]):
                    try:
                        shutil.rmtree(self._dir(old), ignore_errors=True)
                    except SnapshotNotFoundError:
                        log.warning("snapshot retention: skipped a path outside the snapshot directory")
            except Exception:
                SNAPSHOTS.labels(trigger=trigger, result="error").inc()
                raise
        SNAPSHOTS.labels(trigger=trigger, result="ok").inc()
        log.info("snapshot %s written (%s, %d objects)", snapshot.id, trigger, len(snapshot.objects))
        return snapshot

    def load(self, snapshot_id: str) -> Snapshot:
        """Load a recorded snapshot from disk. Raises SnapshotNotFoundError."""
        found = self.store.get_snapshot(snapshot_id)
        if found is None:
            raise SnapshotNotFoundError(snapshot_id)
        path = self._dir(found[1])
        if not path.is_dir():
            raise SnapshotNotFoundError(snapshot_id)
        return load_snapshot(path)
