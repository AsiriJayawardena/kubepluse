"""`pdb_blocks_drain`: a PodDisruptionBudget allows zero disruptions for pods on nodes the upgrade
will drain (data-formats §3.2, "Readiness kinds").

Draining every node in turn is simulated per PDB, for each PDB outside `ignore_namespaces`:
- **Selected pods:** Pods in the PDB's namespace that match `spec.selector` and are not terminal
  (`Succeeded`/`Failed`). In `policy/v1` a nil selector selects nothing and `{}` selects every pod
  in the namespace; in `policy/v1beta1` `{}` selects nothing.
- **Allowed disruptions:** `status.disruptionsAllowed` when present, else computed like the
  disruption controller (`allowed_disruptions`).
- **Firing:** allowed disruptions are 0 and at least one selected pod that a drain evicts through the
  PDB runs on a snapshot node. Every such node is blocked: draining it never completes. DaemonSet-owned
  pods, mirror pods, `Pending` pods and deleting pods are skipped here (`bypasses_pdb`) but still count
  in the arithmetic.
- **Severity:** `high` when a blocked node is a control-plane node, else the entry's severity.

The finding names the PDB (`field` is null); `evidence` lists the blocked nodes and, per node, the
pods on it. `{detail}` is `node: pod, pod; node: pod`, `{node}` the blocked nodes.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.graph.model import GraphError, ObjectRef
from kubepulse.graph.selectors import NOTHING, LabelSelector, SelectorError, label_selector_from_dict
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.checks.pods import (
    bypasses_pdb,
    control_plane_nodes,
    is_deleting,
    is_ready,
    is_terminal,
    pod_labels,
    pods_by_namespace,
)
from kubepulse.prechange.context import AnalysisContext
from kubepulse.prechange.findings import CheckResult, Finding
from kubepulse.prechange.severity import readiness_severity

CONFIDENCE: Final = 0.9
PDB_GROUP: Final = "policy"
_PERCENT_RE: Final = re.compile(r"^(?P<n>[0-9]+)%$")


class IntOrPercentError(ValueError):
    """`minAvailable` / `maxUnavailable` is neither a non-negative integer nor `N%`."""


def scaled_value(raw: Any, total: int) -> int:
    """intstr.GetScaledValueFromIntOrPercent(raw, total, roundUp=true).

    The disruption controller rounds percentages UP for both fields (`roundUp` is the last argument;
    the calls are quoted verbatim, wrapped at the commas):
      maxUnavailable, err = intstr.GetScaledValueFromIntOrPercent(pdb.Spec.MaxUnavailable,
          int(expectedCount), true)
      minAvailable, err = intstr.GetScaledValueFromIntOrPercent(pdb.Spec.MinAvailable,
          int(expectedCount), true)
    Source: https://github.com/kubernetes/kubernetes/blob/master/pkg/controller/disruption/disruption.go
    (`getExpectedPodCount`, read 2026-12-12). The docs say the same:
    "Kubernetes rounds up to the nearest integer, so in this case, 4 Pods must be available. When you
    specify the value maxUnavailable as a percentage, Kubernetes rounds up the number of Pods that may
    be disrupted." https://kubernetes.io/docs/tasks/run-application/configure-pdb/
    """
    if isinstance(raw, bool):
        raise IntOrPercentError(f"{raw!r} is not an integer or percentage")
    if isinstance(raw, int):
        if raw < 0:
            raise IntOrPercentError(f"{raw} is negative")
        return raw
    match = _PERCENT_RE.match(raw) if isinstance(raw, str) else None
    if match is None:
        raise IntOrPercentError(f"{raw!r} is not an integer or percentage")
    return -(-int(match.group("n")) * total // 100)  # ceil(n * total / 100) in integers


@dataclass(frozen=True)
class Allowed:
    value: int
    source: str  # "status" | "computed"
    basis: str  # how the value was obtained, for evidence


def allowed_disruptions(
    spec: Mapping[str, Any], status: Mapping[str, Any], selected: int, healthy: int
) -> Allowed:
    """Allowed disruptions: `status.disruptionsAllowed`, else the disruption controller's arithmetic.

    `getExpectedPodCount` and `updatePdbStatus` in pkg/controller/disruption/disruption.go:
    - maxUnavailable: desiredHealthy = max(0, expected - scaled(maxUnavailable, expected));
    - minAvailable integer: desiredHealthy = minAvailable;
    - minAvailable percentage: desiredHealthy = scaled(minAvailable, expected);
    - neither field: expected stays 0;
    - disruptionsAllowed = currentHealthy - desiredHealthy, and 0 when that is <= 0 or expected <= 0.
    `currentHealthy` is the Ready selected pods. The controller's `expected` is the scale of the pods'
    controllers; this check uses the number of selected (non-terminal) pods instead, which equals the
    scale for a settled workload. Using it rather than the Ready count is the conservative reading of
    data-formats §3.2: selected pods that are not Ready lower the allowance, as they do in the cluster.
    Raises `IntOrPercentError` for a malformed field.
    """
    reported = status.get("disruptionsAllowed")
    if isinstance(reported, int) and not isinstance(reported, bool):
        return Allowed(max(reported, 0), "status", f"status.disruptionsAllowed is {reported}")
    expected = selected
    if spec.get("maxUnavailable") is not None:
        unavailable = scaled_value(spec["maxUnavailable"], expected)
        desired = max(0, expected - unavailable)
        basis = f"maxUnavailable {spec['maxUnavailable']} of {expected} pods"
    elif spec.get("minAvailable") is not None:
        desired = scaled_value(spec["minAvailable"], expected)
        basis = f"minAvailable {spec['minAvailable']} of {expected} pods"
    else:
        desired, expected = 0, 0
        basis = "neither minAvailable nor maxUnavailable is set"
    allowed = healthy - desired
    if expected <= 0 or allowed <= 0:
        allowed = 0
    return Allowed(allowed, "computed", f"{basis}, {healthy} Ready")


def _selector(pdb: Mapping[str, Any], ref: ObjectRef) -> LabelSelector:
    raw = (pdb.get("spec") or {}).get("selector")
    if ref.api_version == "policy/v1beta1" and raw == {}:
        return NOTHING  # policy/v1beta1: an empty selector matches no pods
    return label_selector_from_dict(raw)


def _detail(pods_on: Mapping[str, Sequence[str]]) -> str:
    return "; ".join(f"{node}: {', '.join(pods)}" for node, pods in pods_on.items())


def check_pdb_blocks_drain(entry: KBEntry, ctx: AnalysisContext) -> CheckResult:
    result = CheckResult()
    ignored = {str(ns) for ns in entry.params.get("ignore_namespaces") or []}
    graph = ctx.graph
    pods_in = pods_by_namespace(graph)
    for key, pdb in graph.by_key.items():
        ref = graph.refs[key]
        if ref.group != PDB_GROUP or ref.kind != "PodDisruptionBudget" or ref.namespace in ignored:
            continue
        try:
            selector = _selector(pdb, ref)
        except SelectorError as exc:
            result.errors.append(GraphError(ref, "unparsed_selector", str(exc), "spec.selector"))
            continue
        selected = [
            p
            for p in pods_in.get(ref.namespace, [])
            if not is_terminal(graph.by_key[p]) and selector.matches(pod_labels(graph.by_key[p]))
        ]
        healthy = sum(1 for p in selected if is_ready(graph.by_key[p]) and not is_deleting(graph.by_key[p]))
        spec, status = pdb.get("spec") or {}, pdb.get("status") or {}
        try:
            allowed = allowed_disruptions(spec, status, len(selected), healthy)
        except IntOrPercentError as exc:
            field = "spec.maxUnavailable" if spec.get("maxUnavailable") is not None else "spec.minAvailable"
            result.errors.append(GraphError(ref, "unparsed_value", f"{field}: {exc}", field))
            continue
        if allowed.value > 0:
            continue
        pods_on: dict[str, list[str]] = defaultdict(list)
        for pod_key in selected:
            if bypasses_pdb(graph.by_key[pod_key]):
                continue  # still counted above: selected, and healthy when Ready
            node = graph.runs_on.get(pod_key)
            if node is not None:
                pods_on[node].append(graph.refs[pod_key].name)
        if not pods_on:
            continue
        pods_on = {node: sorted(pods_on[node]) for node in sorted(pods_on)}
        blocked = list(pods_on)
        control_plane = control_plane_nodes(graph, blocked)
        result.findings.append(
            Finding(
                entry=entry,
                ref=ref,
                field=None,
                severity=readiness_severity(entry.severity, bool(control_plane)),
                confidence=CONFIDENCE,
                evidence={
                    "selector": selector.text,
                    "disruptions_allowed": allowed.value,
                    "source": allowed.source,
                    "basis": allowed.basis,
                    "selected_pods": len(selected),
                    "ready_pods": healthy,
                    "blocked_nodes": blocked,
                    "control_plane_nodes": control_plane,
                    "pods": pods_on,
                    "detail": _detail(pods_on),
                },
                message_values={"node": ", ".join(blocked)},
            )
        )
    return result
