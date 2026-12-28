"""A fake Kubernetes API server for kubepulse-core tests (no cluster, no network).

`FakeKubeClient` implements `kubepulse.service.kube.KubeClient` over recorded objects:
- discovery (`/api`, `/apis`, per group-version resource lists) built from `ApiResource`s;
- list with `limit`/`continue` paging; list items come back **without** kind/apiVersion, like the
  real API (informers must fill them in);
- watch from a resourceVersion: events recorded after it, then blocking until `close()`;
- create (POST), replace (PUT, resourceVersion-checked: 409 on mismatch) and merge-patch of
  `/status`, each recorded as a watch event;
- forbidden resources (403), injected errors, and a log of every request path.

Every request goes through `kube.check_path`, exactly like the real client, so a test fails loudly
if anything asks for Secrets.
"""

from __future__ import annotations

import copy
import threading
import time
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from kubepulse.service.cache import ClusterCache
from kubepulse.service.discovery import ApiResource
from kubepulse.service.informer import InformerFactory
from kubepulse.service.kube import KubeApiError, check_path
from kubepulse.snapshot.formats import api_group

LISTWATCH = frozenset({"get", "list", "watch", "create", "update", "patch", "delete"})

# kind -> (plural, namespaced) for the kinds the tests use.
KNOWN_KINDS: dict[tuple[str, str], tuple[str, bool]] = {
    ("", "Node"): ("nodes", False),
    ("", "Namespace"): ("namespaces", False),
    ("", "Pod"): ("pods", True),
    ("", "ConfigMap"): ("configmaps", True),
    ("", "Secret"): ("secrets", True),
    ("", "Service"): ("services", True),
    ("", "ServiceAccount"): ("serviceaccounts", True),
    ("", "Event"): ("events", True),
    ("", "Endpoints"): ("endpoints", True),
    ("apps", "Deployment"): ("deployments", True),
    ("apps", "DaemonSet"): ("daemonsets", True),
    ("apps", "StatefulSet"): ("statefulsets", True),
    ("apps", "ControllerRevision"): ("controllerrevisions", True),
    ("batch", "CronJob"): ("cronjobs", True),
    ("policy", "PodDisruptionBudget"): ("poddisruptionbudgets", True),
    ("coordination.k8s.io", "Lease"): ("leases", True),
    ("crd.projectcalico.org", "BGPPeer"): ("bgppeers", False),
    ("crd.projectcalico.org", "BGPConfiguration"): ("bgpconfigurations", False),
    ("crd.projectcalico.org", "IPPool"): ("ippools", False),
    ("projectcalico.org", "BGPPeer"): ("bgppeers", False),
    ("kubepulse.example.io", "UpgradeAssessment"): ("upgradeassessments", False),
    ("kubepulse.example.io", "RolloutMonitor"): ("rolloutmonitors", False),
    ("kubepulse.example.io", "NodeFacts"): ("nodefacts", False),
    ("kubepulse.example.io", "NodeReport"): ("nodereports", False),
    ("kubepulse.example.io", "RemediationFix"): ("remediationfixes", True),
}

KUBEPULSE_CRDS = (
    ApiResource(
        "kubepulse.example.io", "v1alpha1", "upgradeassessments", "UpgradeAssessment", False, LISTWATCH
    ),
    ApiResource("kubepulse.example.io", "v1alpha1", "rolloutmonitors", "RolloutMonitor", False, LISTWATCH),
    ApiResource("kubepulse.example.io", "v1alpha1", "nodefacts", "NodeFacts", False, LISTWATCH),
    ApiResource("kubepulse.example.io", "v1alpha1", "nodereports", "NodeReport", False, LISTWATCH),
    ApiResource("kubepulse.example.io", "v1alpha1", "remediationfixes", "RemediationFix", True, LISTWATCH),
)
# Resources a real cluster serves that core must never request (or never build informers for).
NEVER = (
    ApiResource("", "v1", "secrets", "Secret", True, LISTWATCH),
    ApiResource("", "v1", "events", "Event", True, LISTWATCH),
    ApiResource("", "v1", "endpoints", "Endpoints", True, LISTWATCH),
    ApiResource("", "v1", "componentstatuses", "ComponentStatus", False, frozenset({"get", "list"})),
    ApiResource("events.k8s.io", "v1", "events", "Event", True, LISTWATCH),
    ApiResource("coordination.k8s.io", "v1", "leases", "Lease", True, LISTWATCH),
    ApiResource("discovery.k8s.io", "v1", "endpointslices", "EndpointSlice", True, LISTWATCH),
    ApiResource("apps", "v1", "controllerrevisions", "ControllerRevision", True, LISTWATCH),
    ApiResource("metrics.k8s.io", "v1beta1", "pods", "PodMetrics", True, frozenset({"get", "list"})),
    ApiResource("custom.metrics.k8s.io", "v1beta2", "things", "MetricValueList", True, LISTWATCH),
    ApiResource("example.dev", "v1", "secrets", "LookalikeSecret", True, LISTWATCH),
)


def merge_patch(target: Any, patch: Any) -> Any:
    """RFC 7386 JSON merge patch: a null deletes the key, mappings merge, anything else replaces."""
    if not isinstance(patch, Mapping):
        return copy.deepcopy(patch)
    out = dict(target) if isinstance(target, Mapping) else {}
    for key, value in patch.items():
        if value is None:
            out.pop(key, None)
        else:
            out[key] = merge_patch(out.get(key), value)
    return out


def resource_for(obj: Mapping[str, Any]) -> ApiResource:
    api_version = str(obj["apiVersion"])
    group = api_group(api_version)
    version = api_version.rpartition("/")[2]
    kind = str(obj["kind"])
    plural, namespaced = KNOWN_KINDS.get(
        (group, kind), (kind.lower() + "s", bool(obj["metadata"].get("namespace")))
    )
    return ApiResource(group, version, plural, kind, namespaced, LISTWATCH)


@dataclass
class _Collection:
    resource: ApiResource
    objects: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    events: list[tuple[int, dict[str, Any]]] = field(default_factory=list)


METADATA_ACCEPT_PREFIX = "application/json;as=PartialObjectMetadata"


def partial_metadata(obj: Mapping[str, Any]) -> dict[str, Any]:
    """The API server's PartialObjectMetadata form of an object (data-formats §1, large clusters)."""
    return {
        "kind": "PartialObjectMetadata",
        "apiVersion": "meta.k8s.io/v1",
        "metadata": copy.deepcopy(obj["metadata"]),
    }


class FakeWatch:
    def __init__(
        self,
        server: FakeKubeClient,
        coll: _Collection,
        rv: int,
        namespace: str | None,
        *,
        metadata_only: bool = False,
    ) -> None:
        self.server = server
        self.coll = coll
        self.rv = rv
        self.namespace = namespace
        self.closed = False
        self.metadata_only = metadata_only

    def __iter__(self) -> Iterator[dict[str, Any]]:
        sent = self.rv
        while not self.closed:
            with self.server.cond:
                pending = [(rv, ev) for rv, ev in self.coll.events if rv > sent and self._in_scope(ev)]
                if not pending:
                    self.server.cond.wait(timeout=0.05)
                    if self.server.end_watches:
                        return
                    continue
            for rv, event in pending:
                sent = rv
                if self.closed:
                    return
                event = copy.deepcopy(event)
                obj = event.get("object")
                if self.metadata_only and isinstance(obj, Mapping) and event.get("type") != "ERROR":
                    event["object"] = partial_metadata(obj)
                yield event

    def _in_scope(self, event: Mapping[str, Any]) -> bool:
        if self.namespace is None:
            return True
        return (event.get("object") or {}).get("metadata", {}).get("namespace") == self.namespace

    def close(self) -> None:
        self.closed = True
        with self.server.cond:
            self.server.cond.notify_all()


class FakeKubeClient:
    def __init__(
        self,
        objects: Iterable[Mapping[str, Any]] = (),
        *,
        server_version: str = "v1.23.17",
        extra_resources: Iterable[ApiResource] = (),
        forbidden: Iterable[str] = (),
        page_size_cap: int | None = None,
        stamp: bool = True,
    ) -> None:
        """`stamp=False` serves the given objects verbatim (no uid, generation or resourceVersion
        added), as recorded kubectl output would be; objects created later are always stamped."""
        self.server_version = server_version
        self.cond = threading.Condition()
        self.collections: dict[tuple[str, str], _Collection] = {}
        self.preferred: dict[str, str] = {}
        self.rv = 100
        self.forbidden = set(forbidden)
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.accepts: list[tuple[str, str, str]] = []  # (method, path, Accept) of requests that set one
        self.patches: list[tuple[str, dict[str, Any]]] = []  # status patches
        self.object_patches: list[tuple[str, dict[str, Any]]] = []  # patches of the object itself
        # Queued failures per (method, path): an exception is raised, None lets the request through
        # (to fail only the nth call). A non-API exception models a transport error that escaped.
        self.errors: dict[tuple[str, str], list[BaseException | None]] = {}
        # Seconds each (method, path) request sleeps before it is answered (slow API server).
        self.delays: dict[tuple[str, str], float] = {}
        self.end_watches = False
        self.page_size_cap = page_size_cap
        for res in (*NEVER, *extra_resources):
            self.add_resource(res)
        for obj in objects:
            self.add(obj, stamp=stamp)

    # ------------------------------------------------------------ set-up helpers

    def add_resource(self, res: ApiResource) -> _Collection:
        key = (res.group, res.plural)
        if key not in self.collections:
            self.collections[key] = _Collection(res)
            self.preferred.setdefault(res.group, res.version)
        return self.collections[key]

    def add(self, obj: Mapping[str, Any], *, event: bool = False, stamp: bool = True) -> dict[str, Any]:
        """Store an object (as the server would after a create). With `event`, also emit ADDED."""
        res = resource_for(obj)
        coll = self.add_resource(res)
        stored = copy.deepcopy(dict(obj))
        meta = stored.setdefault("metadata", {})
        with self.cond:
            self.rv += 1
            if stamp:
                meta.setdefault("uid", str(uuid.uuid4()))
                meta.setdefault("generation", 1)
                meta["resourceVersion"] = str(self.rv)
            coll.objects[(meta.get("namespace") or "", meta["name"])] = stored
            if event:
                coll.events.append((self.rv, {"type": "ADDED", "object": copy.deepcopy(stored)}))
            self.cond.notify_all()
        return stored

    def update(self, obj: Mapping[str, Any], *, event_type: str = "MODIFIED") -> dict[str, Any]:
        res = resource_for(obj)
        coll = self.add_resource(res)
        stored = copy.deepcopy(dict(obj))
        meta = stored["metadata"]
        with self.cond:
            self.rv += 1
            meta["resourceVersion"] = str(self.rv)
            key = (meta.get("namespace") or "", meta["name"])
            if event_type == "DELETED":
                coll.objects.pop(key, None)
            else:
                coll.objects[key] = stored
            coll.events.append((self.rv, {"type": event_type, "object": copy.deepcopy(stored)}))
            self.cond.notify_all()
        return stored

    def emit(self, res: ApiResource, event: dict[str, Any]) -> None:
        """Append a raw watch event (BOOKMARK, ERROR...)."""
        coll = self.add_resource(res)
        with self.cond:
            self.rv += 1
            coll.events.append((self.rv, event))
            self.cond.notify_all()

    def fail_next(self, method: str, path: str, error: BaseException, *, after: int = 0) -> None:
        """Fail the next call of (method, path), or the one `after` successful calls later."""
        queue = self.errors.setdefault((method, path), [])
        queue.extend([None] * after)
        queue.append(error)

    def get_object(self, group: str, plural: str, name: str, namespace: str = "") -> dict[str, Any] | None:
        coll = self.collections.get((group, plural))
        return copy.deepcopy(coll.objects.get((namespace, name))) if coll else None

    def paths(self) -> list[str]:
        return [p for _, p, _ in self.requests]

    # ------------------------------------------------------------ discovery documents

    def _resource_list(self, group: str, version: str) -> dict[str, Any]:
        resources = [
            {
                "name": c.resource.plural,
                "kind": c.resource.kind,
                "namespaced": c.resource.namespaced,
                "verbs": sorted(c.resource.verbs),
            }
            for c in self.collections.values()
            if c.resource.group == group and c.resource.version == version
        ]
        resources.append({"name": "pods/log", "kind": "Pod", "namespaced": True, "verbs": ["get"]})
        return {
            "kind": "APIResourceList",
            "groupVersion": f"{group}/{version}" if group else version,
            "resources": resources,
        }

    def _groups(self) -> dict[str, Any]:
        groups: dict[str, set[str]] = {}
        for coll in self.collections.values():
            if coll.resource.group:
                groups.setdefault(coll.resource.group, set()).add(coll.resource.version)
        return {
            "kind": "APIGroupList",
            "groups": [
                {
                    "name": g,
                    "versions": [{"groupVersion": f"{g}/{v}", "version": v} for v in sorted(vs)],
                    "preferredVersion": {
                        "groupVersion": f"{g}/{self.preferred[g]}",
                        "version": self.preferred[g],
                    },
                }
                for g, vs in sorted(groups.items())
            ],
        }

    # ------------------------------------------------------------ path parsing

    def _parse(self, path: str) -> tuple[_Collection, str | None, str | None, bool]:
        """(collection, namespace, name, status subresource)."""
        segs = [s for s in path.split("/") if s]
        if segs[0] == "api":
            group, version, rest = "", segs[1], segs[2:]
        else:
            group, version, rest = segs[1], segs[2], segs[3:]
        namespace = None
        if len(rest) >= 3 and rest[0] == "namespaces" and (group, rest[2]) in self.collections:
            namespace, rest = rest[1], rest[2:]
        coll = self.collections.get((group, rest[0]))
        if coll is None or coll.resource.version != version:
            raise KubeApiError(404, "NotFound", path=path)
        name = rest[1] if len(rest) > 1 else None
        status = len(rest) > 2 and rest[2] == "status"
        return coll, namespace, name, status

    # ------------------------------------------------------------ KubeClient

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        body: Any = None,
        content_type: str = "application/json",
        timeout: float = 30.0,
        retry: bool = True,
        accept: str | None = None,
    ) -> Any:
        check_path(path)
        assert timeout > 0
        self.requests.append((method, path, dict(query or {})))
        if accept is not None:
            self.accepts.append((method, path, accept))
        delay = self.delays.get((method, path))
        if delay:
            time.sleep(delay)
        queued = self.errors.get((method, path))
        if queued:
            failure = queued.pop(0)
            if failure is not None:
                raise failure
        if path == "/version":
            return {"gitVersion": self.server_version}
        if path == "/api":
            return {"kind": "APIVersions", "versions": ["v1"]}
        if path == "/apis":
            return self._groups()
        segs = [s for s in path.split("/") if s]
        if segs[0] == "api" and len(segs) == 2:
            return self._resource_list("", segs[1])
        if segs[0] == "apis" and len(segs) == 3:
            if (segs[1], segs[2]) not in {
                (c.resource.group, c.resource.version) for c in self.collections.values()
            }:
                raise KubeApiError(404, "NotFound", path=path)
            return self._resource_list(segs[1], segs[2])
        coll, namespace, name, status = self._parse(path)
        if coll.resource.name in self.forbidden:
            raise KubeApiError(403, "Forbidden", method=method, path=path)
        if method == "GET" and name is None:
            listed = self._list(coll, namespace, query or {})
            if accept is not None and accept.startswith(METADATA_ACCEPT_PREFIX):
                listed["kind"] = "PartialObjectMetadataList"
                listed["apiVersion"] = "meta.k8s.io/v1"
                listed["items"] = [{"metadata": item["metadata"]} for item in listed["items"]]
            return listed
        if method == "GET":
            obj = coll.objects.get((namespace or "", name or ""))
            if obj is None:
                raise KubeApiError(404, "NotFound", path=path)
            return copy.deepcopy(obj)
        if method == "POST":
            meta = body["metadata"]
            if (meta.get("namespace") or "", meta["name"]) in coll.objects:
                raise KubeApiError(409, "AlreadyExists", path=path)
            return self.add(body, event=True)
        if method == "PUT":
            current = coll.objects.get((namespace or "", name or ""))
            if current is None:
                raise KubeApiError(404, "NotFound", path=path)
            if body["metadata"].get("resourceVersion") != current["metadata"]["resourceVersion"]:
                raise KubeApiError(409, "Conflict", path=path)
            return self.update(body)
        if method == "PATCH" and status:
            current = coll.objects.get((namespace or "", name or ""))
            if current is None:
                raise KubeApiError(404, "NotFound", path=path)
            assert content_type == "application/merge-patch+json"
            self.patches.append((path, copy.deepcopy(body)))
            updated = copy.deepcopy(current)
            updated["status"] = merge_patch(current.get("status") or {}, body["status"])
            return self.update(updated)
        if method == "PATCH":
            current = coll.objects.get((namespace or "", name or ""))
            if current is None:
                raise KubeApiError(404, "NotFound", path=path)
            assert content_type == "application/merge-patch+json"
            self.object_patches.append((path, copy.deepcopy(body)))
            return self.update(merge_patch(current, body))
        raise AssertionError(f"fake API: unsupported {method} {path}")

    def _list(self, coll: _Collection, namespace: str | None, query: Mapping[str, str]) -> dict[str, Any]:
        with self.cond:
            items = [
                copy.deepcopy(o)
                for (ns, _), o in sorted(coll.objects.items())
                if namespace is None or ns == namespace
            ]
            rv = str(self.rv)
        for item in items:  # like the real API: list items carry no kind/apiVersion
            item.pop("kind", None)
            item.pop("apiVersion", None)
        limit = int(query.get("limit") or 0) or len(items) or 1
        if self.page_size_cap:
            limit = min(limit, self.page_size_cap)
        start = int(query.get("continue") or 0)
        page = items[start : start + limit]
        more = start + limit < len(items)
        metadata: dict[str, Any] = {"resourceVersion": rv}
        if more:
            metadata["continue"] = str(start + limit)
        kind = coll.resource.kind + "List"
        return {"kind": kind, "apiVersion": coll.resource.api_version, "metadata": metadata, "items": page}

    def watch(
        self, path: str, *, query: Mapping[str, str], timeout: float, accept: str | None = None
    ) -> FakeWatch:
        check_path(path)
        assert timeout > 0
        assert query.get("allowWatchBookmarks") == "true"
        self.requests.append(("WATCH", path, dict(query)))
        if accept is not None:
            self.accepts.append(("WATCH", path, accept))
        queued = self.errors.get(("WATCH", path))
        if queued:
            failure = queued.pop(0)
            if failure is not None:
                raise failure
        coll, namespace, _, _ = self._parse(path)
        if coll.resource.name in self.forbidden:
            raise KubeApiError(403, "Forbidden", path=path)
        return FakeWatch(
            self,
            coll,
            int(query.get("resourceVersion") or 0),
            namespace,
            metadata_only=accept is not None and accept.startswith(METADATA_ACCEPT_PREFIX),
        )


def wait_for(predicate: Any, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached in time")


class Running:
    """Discovery plus informers over a fake server into a fresh cache; stopped on exit."""

    def __init__(
        self,
        fake: FakeKubeClient,
        *,
        excluded: Sequence[str] = (),
        informer_kwargs: Mapping[str, Any] | None = None,
    ) -> None:
        self.fake = fake
        self.cache = ClusterCache()
        self.cache.server_version = fake.server_version
        self.factory = InformerFactory(
            fake,
            self.cache,
            excluded=excluded,
            register=self.cache.register,
            unregister=self.cache.unregister,
            informer_kwargs={"retry_failed_seconds": 0.05, **(informer_kwargs or {})},
        )

    def __enter__(self) -> Running:
        self.factory.refresh()
        self.cache.discovery_warnings = list(self.factory.warnings)
        self.cache.discovered = True
        wait_for(self.cache.synced)
        return self

    def __exit__(self, *_: object) -> None:
        self.factory.stop()
