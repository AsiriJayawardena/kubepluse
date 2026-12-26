"""`flag_removed`: a component runs with a flag the target version removes (data-formats §3.2).

Flags match on the **name**: `--flag` and `--flag=value` both count; `--flagged` and `--other=--flag` do not.
`flags[]` lists a family: each listed flag that occurs is its own finding (`evidence.flag`, and the flag
is part of the finding id). `value_regex` restricts matches to flags whose value matches; the rules are
in `kubepulse.prechange.flagmatch`.

Where the flags come from, and what the finding names:

- `kubelet`: NodeFacts `kubelet.flags`. The finding names the Node; `field` is `kubelet.flags`. `flag_source`
  restricts matches to kubeadm's own assignment in `kubeadm-flags.env`, or to everything else, using
  `kubelet.flag_files`. Unknown provenance counts as "everything else". Only collected flags are seen:
  NodeFacts does not read `/etc/sysconfig/kubelet`, systemd drop-ins or the unit's `ExecStart`.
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
from kubepulse.prechange.flagmatch import (
    ANY_SOURCE,
    KUBEADM_SOURCE,
    FlagMatch,
    FlagParamsError,
    FlagSpec,
    find_flag,
)
from kubepulse.snapshot.nodefacts import KubeletFacts

CONFIDENCE = 0.95
KUBE_PROXY_DAEMONSET = "apps/DaemonSet/kube-system/kube-proxy"
_KUBE_PROXY_SPEC = "spec.template.spec"
# The one assignment kubeadm writes and cleans up on upgrade.
KUBEADM_ASSIGNMENT = ("/var/lib/kubelet/kubeadm-flags.env", "KUBELET_KUBEADM_ARGS")


def _finding(
    entry: KBEntry,
    spec: FlagSpec,
    ref: ObjectRef,
    field: str,
    match: FlagMatch,
    *,
    node: str | None,
    source: str,
    flag_source: str | None = None,
) -> Finding:
    matched = match.matched
    evidence: dict[str, object] = {
        "component": spec.component,
        "flag": match.flag,
        "matched": list(matched),
        "source": source,
        "detail": f"{spec.component} runs with {', '.join(matched)}",
    }
    # `{value}` is the matching list item when `value_regex` selected one, else the flag as written.
    values: dict[str, object] = {"value": matched[0]}
    if match.value is not None:
        evidence["value"] = match.value
        values["value"] = match.value
    if flag_source is not None:
        evidence["flag_source"] = flag_source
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
        variant=match.flag if spec.family else None,
    )


def _matches(spec: FlagSpec, items: Sequence[str], *, split_args: bool = False) -> list[FlagMatch]:
    """One match per listed flag that occurs in `items`, in the order the entry lists them."""
    found = (find_flag(items, flag, spec.value_regex, split_args=split_args) for flag in spec.flags)
    return [m for m in found if m is not None]


def _kubelet_matches(spec: FlagSpec, kubelet: KubeletFacts) -> list[tuple[FlagMatch, str | None]]:
    """Matches in the flags `flag_source` selects, each with its `evidence.flag_source`.

    A flag counts as kubeadm's only when every collected occurrence is in `KUBEADM_ASSIGNMENT`; otherwise
    the other occurrences are the finding. kubeadm reads its file as one assignment, so when the variable
    is assigned more than once, none of those assignments counts as kubeadm's."""
    flags = kubelet.flags or ()
    if spec.flag_source == ANY_SOURCE:
        return [(match, None) for match in _matches(spec, flags)]
    want_kubeadm = spec.flag_source == KUBEADM_SOURCE
    if kubelet.flag_files is None:
        return [] if want_kubeadm else [(match, "unknown") for match in _matches(spec, flags)]
    own = [i for i in kubelet.flag_files if (i.file, i.var) == KUBEADM_ASSIGNMENT]
    if len(own) != 1:
        own = []
    others = [i for i in kubelet.flag_files if not own or i is not own[0]]
    elsewhere = _matches(spec, [flag for item in others for flag in item.flags])
    if want_kubeadm:
        outside = {match.flag for match in elsewhere}
        chosen, matches = own, [m for i in own for m in _matches(spec, i.flags) if m.flag not in outside]
    else:
        chosen, matches = others, elsewhere
    out: list[tuple[FlagMatch, str | None]] = []
    for match in matches:
        places = [f"{i.file} ({i.var})" for i in chosen if find_flag(i.flags, match.flag, spec.value_regex)]
        out.append((match, ", ".join(dict.fromkeys(places))))
    return out


def _kubelet(entry: KBEntry, spec: FlagSpec, subjects: Iterable[NodeSubject], result: CheckResult) -> None:
    for subject in subjects:
        if subject.facts is None:
            result.errors.append(missing_facts(subject, "kubelet.flags", "no NodeFacts record"))
        elif subject.facts.kubelet.flags is None:
            result.errors.append(missing_facts(subject, "kubelet.flags", "kubelet flags were not collected"))
        else:
            for match, flag_source in _kubelet_matches(spec, subject.facts.kubelet):
                result.findings.append(
                    _finding(
                        entry,
                        spec,
                        subject.ref,
                        "kubelet.flags",
                        match,
                        node=subject.name,
                        source="node_facts",
                        flag_source=flag_source,
                    )
                )


def _static_pod(
    entry: KBEntry,
    spec: FlagSpec,
    ctx: AnalysisContext,
    subjects: Iterable[NodeSubject],
    result: CheckResult,
    *,
    report_gaps: bool = True,
) -> None:
    """Static-pod flags from NodeFacts. `report_gaps=False` (kube-proxy, usually a DaemonSet) makes a node
    with no record or no `static_pods` list silent; a matching pod with `flags: null` is always an error."""
    component = spec.component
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
            mirror = ctx.graph.refs.get(f"/Pod/kube-system/{component}-{subject.name}")
            for match in _matches(spec, pod.flags):
                result.findings.append(
                    _finding(
                        entry,
                        spec,
                        mirror or subject.ref,
                        field,
                        match,
                        node=subject.name,
                        source="node_facts",
                    )
                )


def _kube_proxy(entry: KBEntry, spec: FlagSpec, ctx: AnalysisContext, result: CheckResult) -> None:
    graph = ctx.graph
    daemonset = graph.by_key.get(KUBE_PROXY_DAEMONSET)
    if daemonset is None:
        return
    pod_spec = ((daemonset.get("spec") or {}).get("template") or {}).get("spec") or {}
    for index, container in enumerate(pod_spec.get("containers") or []):
        if not isinstance(container, dict):
            continue
        for key in ("command", "args"):
            items = container.get(key)
            if not isinstance(items, list):
                continue
            field = f"{_KUBE_PROXY_SPEC}.containers[{index}].{key}"
            for match in _matches(spec, [i for i in items if isinstance(i, str)], split_args=True):
                result.findings.append(
                    _finding(
                        entry,
                        spec,
                        graph.refs[KUBE_PROXY_DAEMONSET],
                        field,
                        match,
                        node=None,
                        source="daemonset",
                    )
                )


def check_flag_removed(entry: KBEntry, ctx: AnalysisContext) -> CheckResult:
    result = CheckResult()
    try:
        spec = FlagSpec.from_params(entry.params)
    except FlagParamsError:
        return result  # rejected by KB validation; never reached for a loaded entry
    if spec.component == "kube-proxy":
        _kube_proxy(entry, spec, ctx, result)
        _static_pod(entry, spec, ctx, node_subjects(ctx), result, report_gaps=False)
    elif spec.component == "kubelet":
        _kubelet(entry, spec, node_subjects(ctx), result)
    else:
        _static_pod(entry, spec, ctx, node_subjects(ctx), result)
    return result
