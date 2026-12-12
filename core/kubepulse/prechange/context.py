"""Inputs shared by every check: the graph, the version transition and opt-in Helm release identities."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from kubepulse.graph.graph import ContextGraph


@dataclass(frozen=True)
class HelmManifest:
    api_version: str
    kind: str
    namespace: str
    name: str


@dataclass(frozen=True)
class HelmRelease:
    """One line of `helm-releases.jsonl` (data-formats §1): manifest identities only."""

    name: str
    namespace: str
    chart: str
    manifests: tuple[HelmManifest, ...]

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> HelmRelease:
        manifests = []
        for m in raw.get("manifests") or []:
            if not isinstance(m, Mapping):
                continue
            manifests.append(
                HelmManifest(
                    api_version=str(m.get("apiVersion") or ""),
                    kind=str(m.get("kind") or ""),
                    namespace=str(m.get("namespace") or ""),
                    name=str(m.get("name") or ""),
                )
            )
        return cls(
            name=str(raw.get("name") or ""),
            namespace=str(raw.get("namespace") or ""),
            chart=str(raw.get("chart") or ""),
            manifests=tuple(manifests),
        )


@dataclass(frozen=True)
class AnalysisContext:
    graph: ContextGraph
    current: str
    target: str
    helm_releases: tuple[HelmRelease, ...] = ()
