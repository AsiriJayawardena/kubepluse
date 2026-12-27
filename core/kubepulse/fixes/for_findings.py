"""The four actions for a finding of the analyzer (data-formats §11), one function each.

A function yields what it could change: a `Draft` with the exact change, or one with the reason why it is
not offered. An action that does not concern the finding yields nothing. The rules look at the check kind,
the objects and the knowledge base entry, never at the name of a scenario or an app.

Whether a change works is not decided here: `plan` puts every draft through the `effect` check.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.fixer.fields import read
from kubepulse.fixes.drafts import (
    Draft,
    Obj,
    Operations,
    controllers_of,
    group_kind,
    key_label,
    label,
    removing,
    setting,
    spec_tokens,
)
from kubepulse.fixes.model import ACCEPT_NEW_LABEL, ADD_TOLERATION, RELAX_PDB, SCALE_OUT
from kubepulse.graph.selectors import SelectorError, accept_calico_label, label_selector_from_dict
from kubepulse.kb.model import KBEntry
from kubepulse.remediation.gitops.jsonpatch import format_pointer
from kubepulse.remediation.patched import SCALED_KINDS, pod_spec, replicas
from kubepulse.snapshot.formats import object_key
from kubepulse.snapshot.model import Snapshot

COPIES: Final = 2
REQUIRED_AFFINITY: Final = ("affinity", "nodeAffinity", "requiredDuringSchedulingIgnoredDuringExecution")


@dataclass(frozen=True)
class FindingCase:
    """One finding of the analyzer, its knowledge base entry and the cluster as it is now."""

    finding: Mapping[str, Any]
    entry: KBEntry
    snapshot: Snapshot
    obj: Obj  # the finding's object as the snapshot holds it

    @property
    def evidence(self) -> Mapping[str, Any]:
        return self.finding.get("evidence") or {}


def accept_new_label(case: FindingCase) -> Iterator[Draft]:
    """A selector that needs a label the upgrade removes accepts its replacement too."""
    if case.entry.check_kind != "selector_depends_on_label":
        return
    old = str(case.entry.params.get("label_key") or "")
    new = case.entry.params.get("replacement_label_key")
    field = str(case.finding.get("field") or "")
    name = label(case.obj)
    if not new:
        title, reason = f"Let {name} select nodes without the label {old}", "no label is known to replace it"
        yield Draft(ACCEPT_NEW_LABEL, title, case.obj, reason=reason)
        return
    title = f"Let {field} of {name} accept the label {new} as well as {old}"
    try:
        operations = _accept_label(case, field, old, str(new))
    except SelectorError as exc:
        yield Draft(ACCEPT_NEW_LABEL, title, case.obj, reason=str(exc))
        return
    yield Draft(ACCEPT_NEW_LABEL, title, case.obj, operations, undo=f"Puts the old {field} back")


def _accept_label(case: FindingCase, field: str, old: str, new: str) -> Operations:
    """The changed selector in its own language; SelectorError when the language has no "or"."""
    language, tokens = case.evidence.get("selector_language"), field.split(".")
    current = read(case.obj, tokens)
    if language == "calico" and isinstance(current, str):
        return setting(case.obj, tokens, accept_calico_label(current, old, new))
    if language == "kubernetes-label-selector-list" and isinstance(current, list):
        return setting(case.obj, tokens, _either(current, old, new))
    if language in ("kubernetes-map", "kubernetes-node-affinity") and pod_spec(case.obj):
        return _accept_in_placement(case.obj, old, new)
    raise SelectorError(f"a selector of this kind cannot say {old} or {new}")


def _either(terms: Sequence[Mapping[str, Any]], old: str, new: str) -> list[dict[str, Any]]:
    """Every alternative that asks for the old label, once as it is and once with the new label."""
    out: list[dict[str, Any]] = []
    for term in terms:
        out.append(copy.deepcopy(dict(term)))
        labels = term.get("matchLabels") or {}
        expressions = term.get("matchExpressions") or []
        if old not in labels and all(e.get("key") != old for e in expressions):
            continue
        other = copy.deepcopy(dict(term))
        if old in labels:
            other["matchLabels"] = {new if k == old else k: v for k, v in labels.items()}
        if expressions:
            other["matchExpressions"] = [
                {**e, "key": new} if e.get("key") == old else dict(e) for e in expressions
            ]
        out.append(other)
    return out


def _accept_in_placement(workload: Obj, old: str, new: str) -> Operations:
    """`nodeSelector` cannot say "or". So its condition on the old label moves into the alternatives of
    the required node affinity, once with each label. The other conditions stay where they are."""
    spec = spec_tokens(workload)
    chosen = read(workload, [*spec, "nodeSelector"]) or {}
    terms = read(workload, [*spec, *REQUIRED_AFFINITY, "nodeSelectorTerms"]) or []
    operations: Operations = ()
    if old in chosen:
        condition = {"key": old, "operator": "In", "values": [chosen[old]]}
        terms = [
            {**t, "matchExpressions": [*(t.get("matchExpressions") or []), condition]} for t in terms or [{}]
        ]
        alone = len(chosen) == 1
        operations = removing(workload, [*spec, "nodeSelector"] if alone else [*spec, "nodeSelector", old])
    affinity = [*spec, *REQUIRED_AFFINITY, "nodeSelectorTerms"]
    return (*operations, *setting(workload, affinity, _either(terms, old, new)))


def add_toleration(case: FindingCase) -> Iterator[Draft]:
    """A workload tolerates the taint that the upgrade adds to nodes it runs on."""
    if case.entry.check_kind != "toleration_missing_for_taint" or not pod_spec(case.obj):
        return
    taint = case.entry.params["taint"]
    toleration = {"key": taint["key"], "operator": "Exists", "effect": taint["effect"]}
    if taint.get("value"):
        toleration |= {"operator": "Equal", "value": taint["value"]}
    tokens = [*spec_tokens(case.obj), "tolerations"]
    operations = setting(case.obj, tokens, [toleration])
    if read(case.obj, tokens) is not None:
        path = format_pointer([*tokens, "-"])
        operations = (operations[0], {"op": "add", "path": path, "value": toleration})
    yield Draft(
        ADD_TOLERATION,
        f"Let {label(case.obj)} run on nodes with the taint {case.evidence.get('taint')}",
        case.obj,
        operations,
        undo="Removes the added toleration",
    )


def scale_out(case: FindingCase) -> Iterator[Draft]:
    """A second copy of the backend of a strict webhook."""
    if case.entry.check_kind != "webhook_blocks_on_failure":
        return
    namespace, _, service = str(case.evidence.get("service") or "").partition("/")
    found = case.snapshot.get(f"/Service/{namespace}/{service}") or {}
    labels = (found.get("spec") or {}).get("selector")
    if not labels:
        return
    selector = label_selector_from_dict({"matchLabels": labels})
    keys = controllers_of(case.snapshot, namespace, selector) or [
        object_key(obj)
        for kind in ("Deployment", "StatefulSet")
        for obj in case.snapshot.objects_of(kind, "apps")
        if obj["metadata"].get("namespace") == namespace and selector.matches(_template_labels(obj))
    ]
    for key in keys:
        workload = case.snapshot.get(key)
        if workload is None:
            continue
        have = replicas(workload)
        title = f"Run {COPIES} copies of {label(workload)} instead of {have}"
        reason = None
        if group_kind(workload) not in SCALED_KINDS:
            title, reason = f"Run more copies of {label(workload)}", "nothing sets how many copies of it run"
        elif have >= COPIES:
            title = f"Run more copies of {label(workload)}"
            reason = f"it already asks for {have} copies"
        yield Draft(
            SCALE_OUT,
            title,
            workload,
            setting(workload, ["spec", "replicas"], COPIES) if reason is None else None,
            undo=f"Goes back to {have} {'copy' if have == 1 else 'copies'}",
            reason=reason,
        )


def _template_labels(workload: Obj) -> Mapping[str, str]:
    return read(workload, ["spec", "template", "metadata", "labels"]) or {}


def relax_pdb(case: FindingCase) -> Iterator[Draft]:
    """A disruption budget that allows no eviction allows one at a time."""
    if case.entry.check_kind != "pdb_blocks_drain":
        return
    spec = case.obj.get("spec") or {}
    namespace = str(case.obj["metadata"].get("namespace") or "")
    controllers = controllers_of(case.snapshot, namespace, label_selector_from_dict(spec.get("selector")))
    field = "minAvailable" if spec.get("minAvailable") is not None else "maxUnavailable"
    old = f"{field}: {spec[field]}" if spec.get(field) is not None else "an empty budget"
    if field == "minAvailable":
        operations = (
            *removing(case.obj, ["spec", "minAvailable"]),
            *setting(case.obj, ["spec", "maxUnavailable"], 1),
        )
    else:
        operations = setting(case.obj, ["spec", "maxUnavailable"], 1)
    yield Draft(
        RELAX_PDB,
        f"Let {label(case.obj)} give up one pod at a time (maxUnavailable: 1 instead of {old})",
        case.obj,
        operations,
        undo=f"Puts {old} back",
        reason=None
        if len(controllers) <= 1
        else f"it covers the pods of {len(controllers)} workloads: "
        + ", ".join(key_label(k) for k in controllers),
    )
