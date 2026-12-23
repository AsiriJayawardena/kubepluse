"""Linking an incident to change records and findings (data-formats §9, "Link" and "Likely trigger change").

Change records come in as `kubepulse.changes.record.ChangeRecord` objects or as §8 documents (store
rows); `ChangeView` reads both. Everything here is a pure function of its arguments.

- `related`: is a change about this incident? Changes to the entity itself (its pods' template is
  part of it), to the ConfigMaps its pods reference, or to its nodes; for `unschedulable` also
  label, taint, cordon, create and delete records of any Node; for `cluster`, every `network`
  record.
- `link`: the related changes within `changeLookbackMinutes` before each open (and re-open) time.
  Linked changes are evidence and can include a change that ended the problem (an uncordon).
- `trigger_change`: the nearest linked change that could have caused the row's signals: made at or
  before `trigger_cutoff` (opening, and the start of the row's first signal plus `TRIGGER_SKEW`), of
  the kind and direction the matched rule names (`rules.CHANGE_KINDS`; a Node record counts for
  `unschedulable` only when it narrows where pods fit, `narrows_scheduling`).
- `is_cordon` and `ends_cordon`: the Node records planned maintenance reads (§9 Lifecycle, "Planned
  maintenance"): a cordon, and an uncordon or the Node's delete.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from kubepulse.changes.summary import ARROW
from kubepulse.incidents.model import CLUSTER, key_kind, parse_time
from kubepulse.incidents.rules import CHANGE_KINDS, CauseRule

_CONTAINER_FIELD: Final = re.compile(
    r"(?:^|\.)(?:containers|initContainers|ephemeralContainers)"
    r"(?:\[(?P<name>[^\]]+)\](?:\.(?P<field>[A-Za-z]+))?)?(?:[.\[]|$)"
)
_KUBELET_VERSION: Final = "status.nodeInfo.kubeletVersion"
_NODE_SCHEDULING: Final = ("metadata.labels", "spec.taints", "spec.unschedulable")
_CORDON_TAINT: Final = "taint +node.kubernetes.io/unschedulable:"  # the controller's mirror of a cordon

# A change made after the signal it would explain had started did not cause it. The skew allows for
# clock differences between the API server, the reporting component (kubelet, scheduler) and core,
# whole-second times on both sides, and records stamped with the time core observed them (§8 `ts`
# when no managedFields entry was touched). It is small next to the time anyone takes to react.
TRIGGER_SKEW: Final = timedelta(seconds=10)


@dataclass(frozen=True)
class ChangeView:
    """The parts of a §8 change record the incident rules read, plus the whole document."""

    id: str
    ts: datetime
    object: str
    op: str
    category: str
    fields: tuple[str, ...]
    summary: tuple[str, ...]
    manager: str | None
    document: Mapping[str, Any]
    actor: str | None = None  # §8 `actor`: user, controller or unknown (planned maintenance reads it)

    @property
    def ts_text(self) -> str:
        return str(self.document.get("ts") or "")


def change_document(change: Any) -> dict[str, Any]:
    """The §8 document of a `ChangeRecord` (its `document()`) or of a store row (a mapping)."""
    if hasattr(change, "document") and callable(change.document):
        return dict(change.document())
    if isinstance(change, Mapping):
        return dict(change)
    raise TypeError("a change record must be a ChangeRecord or a mapping")


def view(change: Any) -> ChangeView | None:
    """A `ChangeView` (as given when it is one), or None for a record without an id, a time or an
    object. Core's incident loop passes views it keeps between evaluations."""
    if isinstance(change, ChangeView):
        return change
    doc = change_document(change)
    ts = parse_time(doc.get("ts"))
    if not doc.get("id") or ts is None or not doc.get("object"):
        return None
    return ChangeView(
        id=str(doc["id"]),
        ts=ts,
        object=str(doc["object"]),
        op=str(doc.get("op") or ""),
        category=str(doc.get("category") or ""),
        fields=tuple(str(f) for f in doc.get("fields") or ()),
        summary=tuple(str(s) for s in doc.get("summary") or ()),
        manager=str(doc["manager"]) if doc.get("manager") else None,
        document=doc,
        actor=str(doc["actor"]) if doc.get("actor") else None,
    )


def views(changes: Iterable[Any]) -> list[ChangeView]:
    """Readable records, newest first (ties by id), each id once."""
    out: dict[str, ChangeView] = {}
    for change in changes:
        v = view(change)
        if v is not None:
            out.setdefault(v.id, v)
    return sorted(out.values(), key=lambda v: (-v.ts.timestamp(), v.id))


# ---------------------------------------------------------------- related


def is_node_scheduling_change(change: ChangeView) -> bool:
    """A Node record that can change where pods fit: labels, taints, cordon, create or delete."""
    if key_kind(change.object) != ("", "Node"):
        return False
    if change.op in ("create", "delete"):
        return True
    return any(f.startswith(_NODE_SCHEDULING) for f in change.fields)


def narrows_scheduling(change: ChangeView) -> bool:
    """A Node record that can leave a pod with nowhere to go (data-formats §9, the `unschedulable`
    direction): a delete, a cordon, a taint added (a taint whose value or effect changed shows as
    one added and one removed), or a label removed or given another value. An uncordon, a taint
    removed, a label added and a create only widen where pods fit. The node lifecycle controller's
    `node.kubernetes.io/unschedulable` taint mirrors a cordon a second later and is not counted:
    the cordon is the cause.

    Read from the record's `summary` lines (`changes/summary.py`: `cordoned`, `taint +…`,
    `label … removed`, `label k: a → b`), which the incident controller's linking cache keeps.
    """
    if not is_node_scheduling_change(change) or change.op == "create":
        return False
    if change.op == "delete":
        return True
    for line in change.summary:
        if line == "cordoned":
            return True
        if line.startswith("taint +") and not line.startswith(_CORDON_TAINT):
            return True
        if line.startswith("label ") and (line.endswith(" removed") or f" {ARROW} " in line):
            return True
    return False


def is_cordon(change: ChangeView) -> bool:
    """A Node record that cordoned the node (`spec.unschedulable` set; summary `cordoned`)."""
    return key_kind(change.object) == ("", "Node") and change.op == "update" and "cordoned" in change.summary


def ends_cordon(change: ChangeView) -> bool:
    """A Node record that ended a cordon: an uncordon (summary `uncordoned`) or the Node's delete."""
    if key_kind(change.object) != ("", "Node"):
        return False
    return change.op == "delete" or (change.op == "update" and "uncordoned" in change.summary)


# The pod-template annotation `kubectl rollout restart` stamps.
RESTART_MARKERS: Final = ("kubectl.kubernetes.io/restartedAt",)


def restart_only(change: ChangeView) -> bool:
    """A record whose every changed field is a restart marker (`kubectl rollout restart` stamps the pod
    template). It only makes the pods re-read what they depend on, so it ranks after content changes
    of the same tier (§9 "Likely trigger change")."""
    return bool(change.fields) and all(any(m in f for m in RESTART_MARKERS) for f in change.fields)


def trigger_cutoff(opened: datetime, signal_starts: Iterable[datetime]) -> datetime:
    """The latest time a likely trigger can have (data-formats §9): the open (or re-open) time, and
    the earliest start of the row's own signals plus `TRIGGER_SKEW`."""
    starts = list(signal_starts)
    return min(opened, min(starts) + TRIGGER_SKEW) if starts else opened


_DNS_NAMES: Final = frozenset({"coredns", "kube-dns", "node-local-dns", "nodelocaldns"})
_DNS_KINDS: Final = frozenset(
    {"ConfigMap", "Deployment", "DaemonSet", "Service", "Endpoints", "EndpointSlice"}
)
_CNI_NAMESPACES: Final = frozenset(
    {"kube-system", "calico-system", "tigera-operator", "kube-flannel", "cilium", "calico-apiserver"}
)
_CNI_NAMES: Final = re.compile(
    r"^(kube-proxy|calico-.*|canal.*|cilium.*|kube-flannel.*|flannel.*|weave-net.*|tigera-operator|"
    r"aws-node|azure-cni.*|antrea-.*)$"
)
_NETWORK_INFRA_KINDS: Final = frozenset({"ConfigMap", "DaemonSet", "Deployment"})


def dns_component(change: ChangeView) -> bool:
    """A record about the cluster DNS components (data-formats §9, "Network causes"): the CoreDNS or
    kube-dns ConfigMap, Deployment and Service in `kube-system`, and NodeLocal DNSCache's ConfigMap and
    DaemonSet. Identified by name, because a record carries the object key, not its labels."""
    parts = change.object.split("/")
    if len(parts) != 4 or parts[2] != "kube-system":
        return False
    _group, kind, _namespace, name = parts
    if kind not in _DNS_KINDS:
        return False
    return name in _DNS_NAMES or (name.startswith("coredns-") and kind == "ConfigMap")


def network_infrastructure(change: ChangeView) -> bool:
    """A record about the pod network's own components: kube-proxy and the CNI's ConfigMaps, DaemonSets
    and Deployments (by name, in the namespaces CNIs install to), or any record of category `network`."""
    if change.category == "network":
        return True
    parts = change.object.split("/")
    if len(parts) != 4:
        return False
    _group, kind, namespace, name = parts
    return kind in _NETWORK_INFRA_KINDS and namespace in _CNI_NAMESPACES and bool(_CNI_NAMES.match(name))


def network_tier(change: ChangeView, probes: Collection[str]) -> int | None:
    """How relevant a record is as the likely trigger of a probe drop (lower is better; None: not a
    candidate). Component relevance comes before recency (§9 "Network causes"):

    - DNS among the dropped probes: tier 0 is a DNS component; tier 1 (only when another probe kind
      dropped too) is the network infrastructure. A generic `network` record, such as an unrelated
      Service, is evidence only for a DNS-only drop;
    - no DNS probe, or the kinds unknown: tier 0 is the network infrastructure (kube-proxy, the CNI,
      category `network`); DNS components are not candidates."""
    if "dns" in probes:
        if dns_component(change):
            return 0
        return 1 if len(set(probes) - {"dns"}) > 0 and network_infrastructure(change) else None
    return 0 if network_infrastructure(change) and not dns_component(change) else None


def related(
    change: ChangeView,
    *,
    entity_kind: str,
    entity_key: str,
    incident_type: str | None,
    configmaps: Iterable[str] = (),
    node_keys: Iterable[str] = (),
) -> bool:
    if entity_kind == "cluster" or entity_key == CLUSTER:
        return change.category == "network" or dns_component(change) or network_infrastructure(change)
    if change.object == entity_key or change.object in set(configmaps) or change.object in set(node_keys):
        return True
    if incident_type == "network":  # a node's probe drop: the same candidates as the cluster's
        return change.category == "network" or dns_component(change) or network_infrastructure(change)
    return incident_type == "unschedulable" and is_node_scheduling_change(change)


def link(
    changes: Sequence[ChangeView],
    *,
    entity_kind: str,
    entity_key: str,
    incident_type: str | None,
    open_times: Sequence[datetime],
    lookback: timedelta,
    configmaps: Iterable[str] = (),
    node_keys: Iterable[str] = (),
) -> list[ChangeView]:
    """Related changes made within `lookback` before any of `open_times` (newest first)."""
    configmaps, node_keys = set(configmaps), set(node_keys)
    out = []
    for change in changes:
        if not any(t - lookback <= change.ts <= t for t in open_times):
            continue
        if related(
            change,
            entity_kind=entity_kind,
            entity_key=entity_key,
            incident_type=incident_type,
            configmaps=configmaps,
            node_keys=node_keys,
        ):
            out.append(change)
    return out


# ---------------------------------------------------------------- the likely trigger


def _container_fields(fields: Iterable[str]) -> set[str | None]:
    """The container fields a record touched: "image", "env", ... or None for a whole container."""
    out: set[str | None] = set()
    for f in fields:
        m = _CONTAINER_FIELD.search(f)
        if m is not None:
            out.add(m.group("field") if m.group("name") else None)
    return out


def matches_kind(
    kind_name: str | None, change: ChangeView, *, entity_key: str, configmaps: Iterable[str] = ()
) -> bool:
    """Can `change` be the likely trigger for a row whose change kind is `kind_name`? Kind and
    direction only; `trigger_change` applies the time rule."""
    kind = CHANGE_KINDS.get(kind_name or "")
    if kind is None:
        return False
    if kind.category is not None:
        return change.category == kind.category
    if kind.configmaps and change.object in set(configmaps):
        return True
    if kind.nodes and narrows_scheduling(change):
        return True
    if change.object != entity_key:
        return False
    if change.op == "create":
        return kind.workload_create
    if change.op != "update":
        return False
    if _container_fields(change.fields) & kind.container_fields:
        return True
    return any(p.search(f) for p in kind.pod_fields for f in change.fields)


def trigger_change(
    rule: CauseRule,
    linked: Sequence[ChangeView],
    *,
    entity_key: str,
    before: datetime,
    configmaps: Iterable[str] = (),
    probes: Collection[str] = (),
) -> ChangeView | None:
    """The nearest linked change made at or before `before` (`trigger_cutoff`) that the rule names
    as a trigger (`matches_kind`). For the `network` row, the candidates come in tiers by the dropped
    `probes` (`network_tier`): the most relevant tier that has one wins, then the nearest in time."""
    configmaps = set(configmaps)
    if rule.change == "network":
        tiered = [
            (tier, c) for c in linked if c.ts <= before and (tier := network_tier(c, probes)) is not None
        ]
        if not tiered:
            return None
        best = min(t for t, _ in tiered)
        return max((c for t, c in tiered if t == best), key=_nearest)
    candidates = [
        c
        for c in linked
        if c.ts <= before and matches_kind(rule.change, c, entity_key=entity_key, configmaps=configmaps)
    ]
    if not candidates:
        return None
    return max(candidates, key=_nearest)


def _nearest(change: ChangeView) -> tuple[bool, datetime, str]:
    """Order within one tier: a content change before a restart-only one, then the nearest in time."""
    return (not restart_only(change), change.ts, change.id)


# ---------------------------------------------------------------- findings


def finding_key(finding: Mapping[str, Any]) -> str:
    """The object key of a §4 finding (or of a store row with an `object_key`)."""
    if isinstance(finding.get("object_key"), str):
        return str(finding["object_key"])
    obj = finding.get("object")
    if isinstance(obj, str):
        return obj
    obj = obj if isinstance(obj, Mapping) else {}
    api_version = str(obj.get("apiVersion") or "")
    group = api_version.rpartition("/")[0] if "/" in api_version else ""
    return f"{group}/{obj.get('kind') or ''}/{obj.get('namespace') or ''}/{obj.get('name') or ''}"


def linked_findings(findings: Iterable[Mapping[str, Any]], entity_key: str) -> list[str]:
    """Ids of the findings on the entity, sorted."""
    return sorted({str(f["id"]) for f in findings if f.get("id") and finding_key(f) == entity_key})
