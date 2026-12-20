"""Events-store test helpers: recorded-style Event objects and the store backend.

`backend()` is a migrated SQLite `Store` (revision 0008 adds the `events` table, data-formats §10).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from incidentfixtures import ts
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store


def backend(tmp_path: Path, *, clock: Callable[[], str] = lambda: ts(0)) -> Store:
    """The Events-store backend of a test: a migrated SQLite store in `tmp_path/events.db`."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    engine = sqlite_engine(tmp_path / "events.db")
    upgrade(engine)
    return Store(engine, clock=clock)


# ---------------------------------------------------------------- Event objects


def k8s_event(
    reason: str,
    note: str,
    *,
    name: str,
    kind: str = "Pod",
    namespace: str = "s14",
    first: str,
    last: str | None = None,
    count: int = 1,
    uid: str | None = None,
    type_: str = "Warning",
    controller: str | None = "kubelet",
    series: bool = False,
    event_name: str | None = None,
    api_version: str = "v1",
    object_uid: str | None = None,
) -> dict[str, Any]:
    """An events.k8s.io/v1 Event as the API server returns it in a list (no kind or apiVersion).

    `series=False` is the form of an Event written through core/v1 (the kubelet): `deprecated*`
    fields carry the count and times. `series=True` is the events.k8s.io form: `eventTime` and
    `series {count, lastObservedTime}` (MicroTime). `object_uid` is `regarding.uid`.
    """
    regarding: dict[str, Any] = {"apiVersion": api_version, "kind": kind, "name": name}
    if kind != "Node":
        regarding["namespace"] = namespace
    if object_uid is not None:
        regarding["uid"] = object_uid
    metadata = {
        "name": event_name or f"{name}.{reason.lower()}",
        "namespace": namespace if kind != "Node" else "default",
        "uid": uid or f"uid-{namespace}-{name}-{reason}",
        "resourceVersion": "1",
        "creationTimestamp": first,
    }
    doc: dict[str, Any] = {
        "metadata": metadata,
        "reason": reason,
        "note": note,
        "type": type_,
        "regarding": regarding,
        "action": "Pulling",
        "reportingInstance": "worker-1",
    }
    if controller is not None:
        doc["reportingController"] = controller
    if series:
        doc["eventTime"] = first.replace("Z", ".123456Z")
        if count > 1:
            doc["series"] = {"count": count, "lastObservedTime": (last or first).replace("Z", ".654321Z")}
    else:
        doc["eventTime"] = None
        doc["deprecatedFirstTimestamp"] = first
        doc["deprecatedLastTimestamp"] = last or first
        doc["deprecatedCount"] = count
        doc["deprecatedSource"] = {"component": "kubelet", "host": "worker-1"}
    return doc


def core_v1_event(
    reason: str, message: str, *, name: str, namespace: str = "s14", first: str, last: str, count: int = 1
) -> dict[str, Any]:
    """A core/v1 Event (the involvedObject form)."""
    return {
        "metadata": {
            "name": f"{name}.{reason.lower()}",
            "namespace": namespace,
            "uid": f"v1-{name}-{reason}",
        },
        "involvedObject": {"apiVersion": "v1", "kind": "Pod", "name": name, "namespace": namespace},
        "reason": reason,
        "message": message,
        "type": "Warning",
        "source": {"component": "kubelet", "host": "worker-1"},
        "firstTimestamp": first,
        "lastTimestamp": last,
        "count": count,
    }


def after_seconds(base: str, seconds: float) -> str:
    return (
        datetime.strptime(base, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC) + timedelta(seconds=seconds)
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
