"""API discovery: which resources core builds informers for (core-service skill, "Informers").

Discovery reads `/api` and `/apis`, then each group version's resource list, preferred version
first, and keeps one entry per (group, plural) the way `kubectl api-resources` does. A resource gets
an informer only when it supports list and watch, is not a subresource, and is not excluded:
- by data-formats §1 (`formats.is_excluded_resource`/`is_excluded_kind`: Secrets, Events, Leases,
  Endpoints, EndpointSlices, ControllerRevisions, ComponentStatuses, `*.metrics.k8s.io`);
- by `core.watch.excludeResources`;
- and, hard-coded, any resource whose plural is `secrets`, in any group.

Metrics API groups are never even asked for their resource lists.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final

from kubepulse.service.kube import KubeApiError, KubeClient, resource_path
from kubepulse.snapshot.formats import EXCLUDED_PLURALS_ANY_GROUP, is_excluded_kind, is_excluded_resource

PARTIAL_DISCOVERY_WARNING: Final = "api-resources: partial discovery (some API groups were unavailable)"
DISCOVERY_TIMEOUT: Final = 20.0


@dataclass(frozen=True, order=True)
class ApiResource:
    """One listable resource at the version core uses for it."""

    group: str
    version: str
    plural: str
    kind: str
    namespaced: bool
    verbs: frozenset[str] = field(default_factory=frozenset, compare=False)

    @property
    def name(self) -> str:
        """`plural` for the core group, else `plural.group` (as `kubectl api-resources -o name`)."""
        return f"{self.plural}.{self.group}" if self.group else self.plural

    @property
    def api_version(self) -> str:
        return f"{self.group}/{self.version}" if self.group else self.version

    def path(self, *, namespace: str | None = None, name: str = "") -> str:
        return resource_path(self.group, self.version, self.plural, namespace=namespace, name=name)


@dataclass
class DiscoveryResult:
    resources: list[ApiResource]
    warnings: list[str]
    # (group, version) pairs whose resource list could not be read. Resources of those versions are
    # missing from `resources` because discovery failed, not because they are gone.
    failed: frozenset[tuple[str, str]] = frozenset()


def is_watchable(resource: ApiResource, excluded: Iterable[str] = ()) -> bool:
    """True if core may build an informer for this resource."""
    if not {"list", "watch"} <= resource.verbs:
        return False
    if resource.plural.lower() in EXCLUDED_PLURALS_ANY_GROUP:
        return False
    if is_excluded_resource(resource.name) or is_excluded_kind(resource.group, resource.kind):
        return False
    return resource.name.lower() not in {e.strip().lower() for e in excluded}


def _group_excluded(group: str) -> bool:
    # is_excluded_resource matches metrics groups by suffix on `plural.group`.
    return is_excluded_resource(f"x.{group}")


def _parse_resource_list(doc: Any, group: str, version: str) -> list[ApiResource]:
    out: list[ApiResource] = []
    resources = doc.get("resources") if isinstance(doc, Mapping) else None
    for item in resources if isinstance(resources, list) else []:
        if not isinstance(item, Mapping):
            continue
        name = item.get("name")
        kind = item.get("kind")
        if not isinstance(name, str) or "/" in name or not isinstance(kind, str):
            continue  # subresources (pods/log, deployments/scale) are not informers
        verbs = item.get("verbs")
        out.append(
            ApiResource(
                group=group,
                version=version,
                plural=name,
                kind=kind,
                namespaced=bool(item.get("namespaced")),
                verbs=frozenset(v for v in verbs if isinstance(v, str))
                if isinstance(verbs, list)
                else frozenset(),
            )
        )
    return out


def discover_all(client: KubeClient) -> DiscoveryResult:
    """Every resource the server offers (one per group and plural), before exclusions."""
    warnings: list[str] = []
    partial = False
    failed: set[tuple[str, str]] = set()
    seen: dict[tuple[str, str], ApiResource] = {}

    def add(group: str, version: str) -> None:
        nonlocal partial
        path = f"/api/{version}" if not group else f"/apis/{group}/{version}"
        try:
            doc = client.request("GET", path, timeout=DISCOVERY_TIMEOUT)
        except KubeApiError:
            partial = True
            failed.add((group, version))
            return
        for res in _parse_resource_list(doc, group, version):
            seen.setdefault((res.group, res.plural), res)

    core = client.request("GET", "/api", timeout=DISCOVERY_TIMEOUT)
    core_versions = core.get("versions") if isinstance(core, Mapping) else None
    for version in core_versions if isinstance(core_versions, list) else ["v1"]:
        if isinstance(version, str):
            add("", version)

    groups_doc = client.request("GET", "/apis", timeout=DISCOVERY_TIMEOUT)
    groups = groups_doc.get("groups") if isinstance(groups_doc, Mapping) else None
    for group in groups if isinstance(groups, list) else []:
        if not isinstance(group, Mapping) or not isinstance(group.get("name"), str):
            continue
        name = str(group["name"])
        if _group_excluded(name):
            continue
        preferred = group.get("preferredVersion")
        preferred_version = preferred.get("version") if isinstance(preferred, Mapping) else None
        versions = [
            v["version"]
            for v in group.get("versions") or []
            if isinstance(v, Mapping) and isinstance(v.get("version"), str)
        ]
        ordered = ([preferred_version] if isinstance(preferred_version, str) else []) + [
            v for v in versions if v != preferred_version
        ]
        for version in ordered:
            add(name, version)

    if partial:
        warnings.append(PARTIAL_DISCOVERY_WARNING)
    return DiscoveryResult(sorted(seen.values(), key=lambda r: r.name), warnings, frozenset(failed))


def discover(client: KubeClient, excluded: Iterable[str] = ()) -> DiscoveryResult:
    """Resources core builds informers for (see `is_watchable`), sorted by name."""
    result = discover_all(client)
    excluded_set = frozenset(excluded)
    return DiscoveryResult(
        [r for r in result.resources if is_watchable(r, excluded_set)], result.warnings, result.failed
    )
