"""The RemediationFix objects in core's own namespace (docs/specs/crds.md, "RemediationFix").

Core may read this kind only there, and only while `remediation.fix.enabled` is true. So the objects have
an informer of their own, which feeds this sink. They never reach the cluster cache, and with it no
snapshot, change record or list of unread resources.
"""

from __future__ import annotations

import copy
import threading
from collections.abc import Iterable, Mapping
from typing import Any, Final

KEEP_DELETED: Final = 100


def _name(raw: Mapping[str, Any]) -> str | None:
    metadata = raw.get("metadata")
    name = metadata.get("name") if isinstance(metadata, Mapping) else None
    return name if isinstance(name, str) and name else None


class _Stage:
    """The pages of a list. They count when the list is complete."""

    def __init__(self, watch: FixWatch) -> None:
        self._watch = watch
        self._fresh: dict[str, Mapping[str, Any]] = {}

    def add_page(self, raw_objects: Iterable[Mapping[str, Any]]) -> None:
        for raw in raw_objects:
            if (name := _name(raw)) is not None:
                self._fresh[name] = raw

    def commit(self) -> None:
        self._watch._swap(self._fresh)


class FixWatch:
    """Informer sink: the newest version of each object that the API server sent, by name."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._objects: dict[str, Mapping[str, Any]] = {}
        self._deleted: dict[str, Mapping[str, Any]] = {}  # the newest deletions, as they were
        self.listed = False
        self.failure: str | None = None  # why the last list did not work

    # ------------------------------------------------------------ InformerSink

    def begin_replace(self, name: str) -> _Stage:
        return _Stage(self)

    def replace(self, name: str, raw_objects: Iterable[Mapping[str, Any]]) -> None:
        stage = self.begin_replace(name)
        stage.add_page(raw_objects)
        stage.commit()

    def _swap(self, fresh: dict[str, Mapping[str, Any]]) -> None:
        with self._lock:
            self._objects = fresh
            self.listed = True
            self.failure = None

    def apply(self, name: str, event_type: str, raw: Mapping[str, Any]) -> None:
        if (key := _name(raw)) is None:
            return
        with self._lock:
            if event_type == "DELETED":
                self._objects.pop(key, None)
                self._deleted[key] = raw
                if len(self._deleted) > KEEP_DELETED:
                    del self._deleted[next(iter(self._deleted))]
            else:
                self._objects[key] = raw

    def mark_failed(self, name: str, reason: str) -> None:
        with self._lock:
            self.failure = reason

    # ------------------------------------------------------------ reads

    def names(self) -> list[str]:
        with self._lock:
            return sorted(self._objects)

    def get(self, name: str) -> Mapping[str, Any] | None:
        """A copy of the object, or None when the API server has none of this name."""
        with self._lock:
            held = self._objects.get(name)
        return None if held is None else copy.deepcopy(held)

    def last(self, name: str) -> Mapping[str, Any] | None:
        """A copy of the object as it was when it was deleted. None when this process did not see that:
        core was down then, or the watch was cut and only the next list showed that it is gone."""
        with self._lock:
            held = self._deleted.get(name)
        return None if held is None else copy.deepcopy(held)
