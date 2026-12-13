"""`flag_removed`: a component runs with a flag the target version removes (data-formats §3.2).

Flags match on the **name**: `--flag` and `--flag=value` both count; `--flagged` and `--other=--flag` do not.

Where the flags come from, and what the finding names:

- `kubelet`: NodeFacts `kubelet.flags`. The finding names the Node; `field` is `kubelet.flags`.
- `kube-apiserver`, `kube-controller-manager`, `kube-scheduler`, `etcd`: NodeFacts
  `static_pods[].flags`. The finding names the mirror Pod `kube-system/<component>-<node>` when the
  snapshot holds it, otherwise the Node; `field` is `static_pods[<component>].flags` either way
  (the flags come from the facts, not from the Pod).
- `kube-proxy`: `command` and `args` of the containers of the `kube-system/kube-proxy` DaemonSet. The
  finding names the DaemonSet; `field` is the matching container's `command` or `args` path. Where kube-proxy
  runs as a static pod (kops), NodeFacts `static_pods[kube-proxy].flags` are read too and the finding follows
  the static-pod rule. A node with no kube-proxy static pod, no NodeFacts record or no `static_pods` list is
  no finding and no error (the DaemonSet is the usual deployment); a kube-proxy static pod with `flags: null`
  is `missing_facts`.

The `kube-proxy` ConfigMap holds a configuration file, not flags, so it is matched only by entries that
use `config_value`. A cluster without the kube-proxy DaemonSet (for example Cilium's replacement)
produces no finding and no error.

Missing facts are never a silent pass. A node with no NodeFacts record, or with `null` for the source
being read (`kubelet.flags`, `static_pods`, or a matching static pod's `flags`), records a
`missing_facts` error. A static-pod component that is absent from a known `static_pods` list (a worker
node) is not an error: the node does not run it.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from kubepulse.graph.model import ObjectRef
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.checks.nodes import NodeSubject, missing_facts, node_subjects
from kubepulse.prechange.context import AnalysisContext
from kubepulse.prechange.findings import CheckResult, Finding

CONFIDENCE = 0.95
KUBE_PROXY_DAEMONSET = "apps/DaemonSet/kube-system/kube-proxy"
_KUBE_PROXY_SPEC = "spec.template.spec"


def matching_flags(flags: Iterable[str], flag: str) -> list[str]:
    """The items of `flags` that are `flag` or `flag=value`."""
    return [item for item in flags if item == flag or item.startswith(flag + "=")]


def _finding(
    entry: KBEntry,
    ref: ObjectRef,
    field: str,
    matched: Sequence[str],
    *,
    node: str | None,
    source: str,
) -> Finding:
    params = entry.params
    evidence: dict[str, object] = {
        "component": params["component"],
        "flag": params["flag"],
        "matched": list(matched),
        "source": source,
        "detail": f"{params['component']} runs with {', '.join(matched)}",
    }
    values: dict[str, object] = {"value": matched[0]}
    if node is not None:
        evidence["node"] = node
        values["node"] = node
    return Finding(
        entry=entry,
        ref=ref,
        field=field,
        severity=entry.severity,
        confidence=CONFIDENCE,
        evidence=evidence,
        message_values=values,
    )


def _kubelet(entry: KBEntry, subjects: Iterable[NodeSubject], result: CheckResult) -> None:
    flag = str(entry.params["flag"])
    for subject in subjects:
        if subject.facts is None:
            result.errors.append(missing_facts(subject, "kubelet.flags", "no NodeFacts record"))
        elif subject.facts.kubelet.flags is None:
            result.errors.append(missing_facts(subject, "kubelet.flags", "kubelet flags were not collected"))
        else:
            matched = matching_flags(subject.facts.kubelet.flags, flag)
            if matched:
                result.findings.append(
                    _finding(
                        entry, subject.ref, "kubelet.flags", matched, node=subject.name, source="node_facts"
                    )
                )


def _static_pod(
    entry: KBEntry,
    ctx: AnalysisContext,
    subjects: Iterable[NodeSubject],
    result: CheckResult,
    *,
    report_gaps: bool = True,
) -> None:
    """Static-pod flags from NodeFacts. `report_gaps=False` (kube-proxy, usually a DaemonSet) makes a node
    with no record or no `static_pods` list silent; a matching pod with `flags: null` is always an error."""
    component, flag = str(entry.params["component"]), str(entry.params["flag"])
    field = f"static_pods[{component}].flags"
    for subject in subjects:
        if subject.facts is None:
            if report_gaps:
                result.errors.append(missing_facts(subject, "static_pods", "no NodeFacts record"))
            continue
        if subject.facts.static_pods is None:
            if report_gaps:
                result.errors.append(missing_facts(subject, "static_pods", "static pods were not collected"))
            continue
        for pod in subject.facts.static_pods:
            if pod.component != component:
                continue
            if pod.flags is None:
                result.errors.append(missing_facts(subject, field, f"{component} flags were not collected"))
                continue
            matched = matching_flags(pod.flags, flag)
            if not matched:
                continue
            mirror = ctx.graph.refs.get(f"/Pod/kube-system/{component}-{subject.name}")
            result.findings.append(
                _finding(entry, mirror or subject.ref, field, matched, node=subject.name, source="node_facts")
            )


def _kube_proxy(entry: KBEntry, ctx: AnalysisContext, result: CheckResult) -> None:
    graph = ctx.graph
    daemonset = graph.by_key.get(KUBE_PROXY_DAEMONSET)
    if daemonset is None:
        return
    flag = str(entry.params["flag"])
    spec = ((daemonset.get("spec") or {}).get("template") or {}).get("spec") or {}
    for index, container in enumerate(spec.get("containers") or []):
        if not isinstance(container, dict):
            continue
        for key in ("command", "args"):
            items = container.get(key)
            if not isinstance(items, list):
                continue
            matched = matching_flags((i for i in items if isinstance(i, str)), flag)
            if matched:
                field = f"{_KUBE_PROXY_SPEC}.containers[{index}].{key}"
                result.findings.append(
                    _finding(
                        entry, graph.refs[KUBE_PROXY_DAEMONSET], field, matched, node=None, source="daemonset"
                    )
                )


def check_flag_removed(entry: KBEntry, ctx: AnalysisContext) -> CheckResult:
    result = CheckResult()
    component = str(entry.params["component"])
    if component == "kube-proxy":
        _kube_proxy(entry, ctx, result)
        _static_pod(entry, ctx, node_subjects(ctx), result, report_gaps=False)
    elif component == "kubelet":
        _kubelet(entry, node_subjects(ctx), result)
    else:
        _static_pod(entry, ctx, node_subjects(ctx), result)
    return result
