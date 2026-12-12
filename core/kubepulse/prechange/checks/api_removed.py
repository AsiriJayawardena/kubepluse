"""`api_removed`: objects applied with, or manifests using, a group/version/kind the target stops serving.

Evidence sources, per object of the entry's kind (any group: `Ingress` moved from `extensions` to
`networking.k8s.io`, and a live object read at the new version still records the old one):
- the object's own `apiVersion` (manifests, or a snapshot read at the old version);
- reduced `metadata.managedFields[].apiVersion` (which API version each manager used);
- the reduced `kubectl.kubernetes.io/last-applied-configuration` `apiVersion`;
- opt-in Helm release manifest identities (`helm-releases.jsonl`).

One finding per object per removed GVK: sources for the same (kind, namespace, name) are merged,
and the finding names the live snapshot object when there is one.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from kubepulse.graph.model import ObjectRef
from kubepulse.kb.model import KBEntry
from kubepulse.prechange.context import AnalysisContext
from kubepulse.prechange.findings import CheckResult, Finding
from kubepulse.snapshot.formats import LAST_APPLIED_ANNOTATION, api_group

CONFIDENCE_DIRECT = 0.95  # the object or manifest itself uses the removed version
CONFIDENCE_HISTORY = 0.8  # only managedFields or last-applied record it (a client used it earlier)


def _sources(obj: Mapping[str, Any], gv: str) -> list[str]:
    via: list[str] = []
    if obj.get("apiVersion") == gv:
        via.append("apiVersion")
    metadata = obj.get("metadata") or {}
    for entry in metadata.get("managedFields") or []:
        if isinstance(entry, Mapping) and entry.get("apiVersion") == gv:
            via.append(f"managedFields:{entry.get('manager') or '?'}")
    annotation = (metadata.get("annotations") or {}).get(LAST_APPLIED_ANNOTATION)
    if isinstance(annotation, str):
        try:
            applied = json.loads(annotation)
        except ValueError:
            applied = None
        if isinstance(applied, Mapping) and applied.get("apiVersion") == gv:
            via.append("last-applied")
    return via


def check_api_removed(entry: KBEntry, ctx: AnalysisContext) -> CheckResult:
    result = CheckResult()
    group, version, kind = (str(entry.params[k]) for k in ("group", "version", "kind"))
    gv = f"{group}/{version}" if group else version
    replacement = entry.params.get("replacement")

    # (kind, namespace, name) -> (reference, sources)
    hits: dict[tuple[str, str, str], tuple[ObjectRef, set[str]]] = {}
    for obj in ctx.graph.objects:
        if obj.get("kind") != kind:
            continue
        sources = _sources(obj, gv)
        if sources:
            ref = ObjectRef.of(obj)
            hits[(ref.kind, ref.namespace, ref.name)] = (ref, set(sources))
    for release in ctx.helm_releases:
        for manifest in release.manifests:
            if manifest.api_version != gv or manifest.kind != kind:
                continue
            identity = (manifest.kind, manifest.namespace, manifest.name)
            source = f"helm:{release.namespace}/{release.name}"
            if identity in hits:
                hits[identity][1].add(source)
            else:
                ref = ObjectRef(api_group(gv), kind, manifest.namespace, manifest.name, gv)
                hits[identity] = (ref, {source})

    for ref, via in hits.values():
        direct = "apiVersion" in via or any(v.startswith("helm:") for v in via)
        evidence: dict[str, Any] = {
            "api_version": gv,
            "kind": kind,
            "via": sorted(via),
            "detail": f"uses {gv} {kind} (via {', '.join(sorted(via))})",
        }
        if replacement:
            evidence["replacement"] = replacement
        result.findings.append(
            Finding(
                entry=entry,
                ref=ref,
                field=None,
                severity=entry.severity,
                confidence=CONFIDENCE_DIRECT if direct else CONFIDENCE_HISTORY,
                evidence=evidence,
                message_values={"value": gv},
            )
        )
    return result
