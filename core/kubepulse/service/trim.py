"""Large-cluster trimming of reduced objects (data-formats §1, "Large-cluster mode (core's cache)").

With core's large-cluster mode on, the cache drops, on ingest and after the §1 reduction, fields that
no part of core reads, and keeps the per-pod and per-node CNI bookkeeping kinds as metadata only:

- Node: `status.images`, `status.volumesAttached`, `status.volumesInUse`.
- Pod: `status.hostIPs`, `status.podIPs`, and the runtime fields of each container status
  (`CONTAINER_STATUS_TRIMMED`) in the three container-status lists.
- Objects the change journal never records (a controller owner reference, or a runtime-state kind of
  `changes.record.SKIPPED_KINDS`): `metadata.managedFields` keeps `{manager, apiVersion}` per entry,
  one entry per distinct pair, in first-seen order. `api_removed` reads only those two keys (as a
  set of managers per API version); the journal reads `operation` and `time` only of objects it
  records.
- `METADATA_ONLY_KINDS`: `{apiVersion, kind, metadata}`, with the managedFields rule above.

Every function is pure: the input is never modified, and the result shares the parts it did not
change (it is the input itself when nothing is trimmed). Trimming is idempotent.

`TRIMMED_PATHS` lists the trimmed fields as KB dot paths, so a core test can refuse a KB entry that
would read one of them (`tests/service/test_service_trim.py`).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from kubepulse.changes.record import SKIPPED_KINDS, controlled
from kubepulse.service.crds import GROUP as KUBEPULSE_GROUP
from kubepulse.snapshot.formats import api_group

NODE_STATUS_TRIMMED: Final = ("images", "volumesAttached", "volumesInUse")
POD_STATUS_TRIMMED: Final = ("hostIPs", "podIPs")
CONTAINER_STATUS_LISTS: Final = ("containerStatuses", "initContainerStatuses", "ephemeralContainerStatuses")
CONTAINER_STATUS_TRIMMED: Final = (
    "allocatedResources",
    "allocatedResourcesStatus",
    "resources",
    "user",
    "volumeMounts",
    "imageID",
    "containerID",
)
MANAGED_FIELDS_SLIM: Final = ("manager", "apiVersion")

# The per-pod and per-node CNI bookkeeping kinds of the journal's runtime-state list: watched as
# PartialObjectMetadata and kept as metadata. KubePulse's own NodeFacts and NodeReport are read in
# full (snapshots, rollouts, the NodeReport fallback), so they are not here.
METADATA_ONLY_KINDS: Final[frozenset[tuple[str, str]]] = frozenset(
    kind for kind in SKIPPED_KINDS if kind[0] != KUBEPULSE_GROUP
)

# The trimmed fields as KB dot paths, per (group, kind); `*` is any kind.
TRIMMED_PATHS: Final[dict[tuple[str, str], tuple[str, ...]]] = {
    ("", "Node"): tuple(f"status.{f}" for f in NODE_STATUS_TRIMMED),
    ("", "Pod"): (
        *(f"status.{f}" for f in POD_STATUS_TRIMMED),
        *(f"status.{lst}[].{f}" for lst in CONTAINER_STATUS_LISTS for f in CONTAINER_STATUS_TRIMMED),
    ),
    ("*", "*"): ("metadata.managedFields[].operation", "metadata.managedFields[].time"),
}

# The API server's metadata-only forms (PartialObjectMetadata), with full JSON as the fallback for
# a server that cannot give them; the cache trims a full object to the same metadata.
ACCEPT_METADATA_LIST: Final = (
    "application/json;as=PartialObjectMetadataList;g=meta.k8s.io;v=v1,application/json"
)
ACCEPT_METADATA_WATCH: Final = "application/json;as=PartialObjectMetadata;g=meta.k8s.io;v=v1,application/json"
PARTIAL_KINDS: Final = frozenset({"PartialObjectMetadata", "PartialObjectMetadataList"})


def is_metadata_only(group: str, kind: str) -> bool:
    return (group, kind) in METADATA_ONLY_KINDS


def journal_skips(obj: Mapping[str, Any]) -> bool:
    """Whether the change journal never records this object (`changes.record.build_record`)."""
    group = api_group(str(obj.get("apiVersion") or ""))
    return (group, str(obj.get("kind") or "")) in SKIPPED_KINDS or controlled(obj)


def slim_managed_fields(entries: list[Any]) -> list[dict[str, Any]]:
    """`{manager, apiVersion}` per entry (the keys present), one per distinct pair, first seen first."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[Any, Any]] = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        pair = (entry.get("manager"), entry.get("apiVersion"))
        try:
            if pair in seen:
                continue
            seen.add(pair)
        except TypeError:  # an unhashable value: keep the entry, never merge it
            pass
        out.append({k: entry[k] for k in MANAGED_FIELDS_SLIM if k in entry})
    return out


def _slim_metadata(metadata: Mapping[str, Any]) -> Mapping[str, Any]:
    entries = metadata.get("managedFields")
    if not isinstance(entries, list):
        return metadata
    slim = slim_managed_fields(entries)
    if slim == entries:
        return metadata
    return {**metadata, "managedFields": slim}


def metadata_form(obj: Mapping[str, Any]) -> dict[str, Any]:
    """`{apiVersion, kind, metadata}` of an object (managedFields slimmed; it is a runtime-state kind)."""
    out: dict[str, Any] = {"apiVersion": obj.get("apiVersion"), "kind": obj.get("kind")}
    metadata = obj.get("metadata")
    if isinstance(metadata, Mapping):
        out["metadata"] = dict(_slim_metadata(metadata))
    return out


def _trim_container_statuses(status: Mapping[str, Any]) -> dict[str, Any] | None:
    """`status` without the container statuses' runtime fields, or None when there is nothing to drop."""
    changed: dict[str, Any] = {}
    for name in CONTAINER_STATUS_LISTS:
        entries = status.get(name)
        if not isinstance(entries, list):
            continue
        if not any(isinstance(e, Mapping) and any(f in e for f in CONTAINER_STATUS_TRIMMED) for e in entries):
            continue
        changed[name] = [
            {k: v for k, v in e.items() if k not in CONTAINER_STATUS_TRIMMED} if isinstance(e, Mapping) else e
            for e in entries
        ]
    if not changed and not any(f in status for f in POD_STATUS_TRIMMED):
        return None
    out = {k: v for k, v in status.items() if k not in POD_STATUS_TRIMMED}
    out.update(changed)
    return out


def trim_object(obj: Mapping[str, Any]) -> Mapping[str, Any]:
    """The large-cluster form of a reduced object (module docstring). The input itself when nothing
    is trimmed; otherwise a new top-level dict sharing every part that did not change."""
    group = api_group(str(obj.get("apiVersion") or ""))
    kind = str(obj.get("kind") or "")
    if is_metadata_only(group, kind):
        form = metadata_form(obj)
        return obj if form == obj else form
    out: dict[str, Any] | None = None
    metadata = obj.get("metadata")
    if isinstance(metadata, Mapping) and journal_skips(obj):
        slim = _slim_metadata(metadata)
        if slim is not metadata:
            out = dict(obj)
            out["metadata"] = slim
    status = obj.get("status")
    if group == "" and isinstance(status, Mapping):
        trimmed: dict[str, Any] | None = None
        if kind == "Node" and any(f in status for f in NODE_STATUS_TRIMMED):
            trimmed = {k: v for k, v in status.items() if k not in NODE_STATUS_TRIMMED}
        elif kind == "Pod":
            trimmed = _trim_container_statuses(status)
        if trimmed is not None:
            out = out if out is not None else dict(obj)
            out["status"] = trimmed
    return obj if out is None else out


def partial_to_resource(raw: Mapping[str, Any], kind: str, api_version: str) -> Mapping[str, Any]:
    """A PartialObjectMetadata item or watch object with the real resource's kind and apiVersion
    (list items may carry neither; a server without the metadata form sends the full object)."""
    raw_kind = raw.get("kind")
    if raw_kind is None or raw_kind in PARTIAL_KINDS:
        return {**raw, "kind": kind, "apiVersion": api_version}
    return raw
