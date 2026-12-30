"""A suggested patch applied to one object in memory (data-formats §6: the `effect` step, rule 3).

`patched_object` returns what the API server would store, as far as the reduced object allows:

- `json-patch`: RFC 6902 (`gitops/jsonpatch.py`);
- `strategic-merge` on a built-in kind: the Kubernetes strategic merge. Lists with a merge key
  (`MERGE_KEYS`, read from the `patchStrategy` and `patchMergeKey` tags of `k8s.io/api` v0.32) are
  merged entry by entry; every other list is replaced whole, `tolerations` included;
- `strategic-merge` on a custom resource: a plain merge patch (RFC 7386). The API server has no
  strategic merge for custom resources, so a `$` directive there is refused;
- `manifest`: the body replaces the object. `status` and what the server owns in `metadata` stay.

Objects are the snapshot's reduced ones. The values KubePulse hides (env literals, the data of most
ConfigMaps) are the text `<redacted>`: a patch may replace one, but its result cannot be computed
when it depends on one (`CannotSimulateError`), and it may never write that text (`hidden_write`).
Nothing here talks to a cluster, and no input is changed.

`pod_spec`, `containers` and `replicas` read a workload before and after a patch, for the effect step
and the unsafe taxonomy.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator, Mapping, Sequence
from typing import Any, Final

from kubepulse.graph.adapters import CALICO_GROUPS, POD_SPEC_PATHS, pod_spec_of
from kubepulse.remediation.gitops import jsonpatch
from kubepulse.remediation.gitops.jsonpatch import PatchError
from kubepulse.snapshot.formats import LAST_APPLIED_ANNOTATION, REDACTED, REDACTED_KEYS_FIELD, api_group

# API groups served by Kubernetes itself: those of `k8s.io/api` v0.32, CRDs and API services. A CRD
# can use a `*.k8s.io` group too (the Gateway API does), so the list is explicit.
BUILT_IN_GROUPS: Final = frozenset(
    {
        "",
        "apps",
        "autoscaling",
        "batch",
        "extensions",
        "policy",
        "admissionregistration.k8s.io",
        "apiextensions.k8s.io",
        "apiregistration.k8s.io",
        "authentication.k8s.io",
        "authorization.k8s.io",
        "certificates.k8s.io",
        "coordination.k8s.io",
        "discovery.k8s.io",
        "events.k8s.io",
        "flowcontrol.apiserver.k8s.io",
        "networking.k8s.io",
        "node.k8s.io",
        "rbac.authorization.k8s.io",
        "resource.k8s.io",
        "scheduling.k8s.io",
        "storage.k8s.io",
        "storagemigration.k8s.io",
    }
)
# List field -> the key its entries are merged by. `ports`, `secrets` and `imagePullSecrets` depend on
# where they are (`_merge_key`). Lists that are not named here are atomic.
MERGE_KEYS: Final[Mapping[str, str]] = {
    "containers": "name",
    "initContainers": "name",
    "ephemeralContainers": "name",
    "volumes": "name",
    "env": "name",
    "schedulingGates": "name",
    "resourceClaims": "name",
    "webhooks": "name",
    "matchConditions": "name",
    "variables": "name",
    "volumeMounts": "mountPath",
    "volumeDevices": "devicePath",
    "hostAliases": "ip",
    "topologySpreadConstraints": "topologyKey",
    "ownerReferences": "uid",
}
CONTAINER_LISTS: Final = ("containers", "initContainers", "ephemeralContainers")
# (group, kind) of the workloads whose number of copies `spec.replicas` sets.
SCALED_KINDS: Final = frozenset(
    {("apps", "Deployment"), ("apps", "StatefulSet"), ("apps", "ReplicaSet"), ("", "ReplicationController")}
)
# Lists of plain values that a strategic merge adds to instead of replacing.
MERGED_SETS: Final = frozenset({"finalizers"})
# (kind, path) of the maps a strategic merge replaces whole (`patchStrategy: replace`).
REPLACED_MAPS: Final = frozenset({("PodDisruptionBudget", ("spec", "selector"))})
# `metadata` fields the API server keeps by itself: they never count as a change.
BOOKKEEPING: Final = frozenset(
    {
        "managedFields",
        "uid",
        "resourceVersion",
        "generation",
        "creationTimestamp",
        "deletionTimestamp",
        "deletionGracePeriodSeconds",
        "selfLink",
    }
)
_PATCH: Final = "$patch"
_RETAIN: Final = "$retainKeys"
_ORDER: Final = "$setElementOrder/"
_DELETE_PRIMITIVES: Final = "$deleteFromPrimitiveList/"


class CannotSimulateError(ValueError):
    """The patch may well be right, but its result depends on a value KubePulse does not keep."""


def is_built_in(api_version: str) -> bool:
    """Whether Kubernetes itself serves the API group (and so understands strategic merges)."""
    return api_group(api_version) in BUILT_IN_GROUPS


def target_key(objects: Mapping[str, Any], target: Mapping[str, Any]) -> str | None:
    """The key of the object a patch targets, or None when `objects` does not hold it.

    Calico serves its objects under two API groups. They are the same objects, and the context graph
    keeps the `crd.projectcalico.org` copy, so that copy comes first here too.
    """
    group = api_group(str(target.get("apiVersion") or ""))
    groups = CALICO_GROUPS if group in CALICO_GROUPS else (group,)
    rest = "/".join(str(target.get(k) or "") for k in ("kind", "namespace", "name"))
    return next((key for g in groups if (key := f"{g}/{rest}") in objects), None)


def _pod_spec_path(obj: Mapping[str, Any]) -> str | None:
    return POD_SPEC_PATHS.get((api_group(str(obj.get("apiVersion") or "")), str(obj.get("kind") or "")))


def pod_spec(obj: Mapping[str, Any]) -> Mapping[str, Any]:
    """The pod spec of a Pod or of a workload's template; empty for any other kind."""
    path = _pod_spec_path(obj)
    return (pod_spec_of(obj, path) if path is not None else None) or {}


def pod_spec_pointer(obj: Mapping[str, Any]) -> str:
    """The JSON pointer of that pod spec: `/spec/template/spec` for a Deployment."""
    return jsonpatch.format_pointer((_pod_spec_path(obj) or "").split("."))


def containers(obj: Mapping[str, Any]) -> Iterator[tuple[str, str, Mapping[str, Any]]]:
    """(name, JSON pointer, container) of every container of a Pod or a workload."""
    spec, path = pod_spec(obj), (_pod_spec_path(obj) or "").split(".")
    for field in CONTAINER_LISTS:
        entries = spec.get(field)
        for index, container in enumerate(entries if isinstance(entries, list) else ()):
            if isinstance(container, Mapping):
                pointer = jsonpatch.format_pointer([*path, field, str(index)])
                yield str(container.get("name") or ""), pointer, container


def replicas(obj: Mapping[str, Any]) -> int:
    """`spec.replicas` of a workload in `SCALED_KINDS`; the API server's default is 1."""
    spec = obj.get("spec")
    value = spec.get("replicas") if isinstance(spec, Mapping) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else 1


def with_hidden_keys(obj: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of `obj` in which a ConfigMap reduced to its key names has them as `data` again, each
    with the stand-in text, so that a patch on one key applies and the others stay."""
    out: dict[str, Any] = copy.deepcopy(dict(obj))
    names = out.get(REDACTED_KEYS_FIELD)
    if isinstance(names, list):
        data = out.get("data")
        out["data"] = {**{str(n): REDACTED for n in names}, **(data if isinstance(data, dict) else {})}
    return out


def comparable(obj: Mapping[str, Any]) -> dict[str, Any]:
    """`obj` without `status`, the bookkeeping of the API server and kubectl, and `null` members, to
    compare two states."""
    out: dict[str, Any] = _clean(with_hidden_keys(obj), directives=False)
    for name in ("status", REDACTED_KEYS_FIELD):
        out.pop(name, None)
    metadata = out.get("metadata")
    if isinstance(metadata, dict):
        for name in BOOKKEEPING:
            metadata.pop(name, None)
        if isinstance(metadata.get("annotations"), dict):
            metadata["annotations"].pop(LAST_APPLIED_ANNOTATION, None)
        for name in ("annotations", "labels"):
            if not metadata.get(name):
                metadata.pop(name, None)
    return out


def hidden_write(patch: Mapping[str, Any]) -> str | None:
    """The JSON pointer where the patch writes (or tests for) the stand-in text `<redacted>`, or None.

    Applied to the cluster, such a patch would overwrite a real value with that text."""

    def find(value: Any, path: tuple[str, ...]) -> tuple[str, ...] | None:
        if isinstance(value, str):
            return path if REDACTED in value else None
        children: Sequence[tuple[Any, Any]] = ()
        if isinstance(value, Mapping):
            children = list(value.items())
        elif isinstance(value, list):
            children = list(enumerate(value))
        return next((hit for k, v in children if (hit := find(v, (*path, str(k)))) is not None), None)

    body = patch.get("body")
    if patch.get("format") == "json-patch" and isinstance(body, list):
        for op in body:
            hit = find(op.get("value"), tuple(jsonpatch.parse_pointer(str(op.get("path") or ""))))
            if hit is not None:
                return jsonpatch.format_pointer(hit)
        return None
    hit = find(body, ())
    return None if hit is None else jsonpatch.format_pointer(hit)


def patched_object(obj: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any] | None:
    """The object after the patch, as a new dict; None when the patch deletes the whole object.

    Raises PatchError when the API server would refuse the patch, and CannotSimulateError when the
    result depends on a value KubePulse hides.
    """
    base = with_hidden_keys(obj)
    body = patch.get("body")
    fmt = patch.get("format")
    if fmt == "json-patch":
        out = _json_patch(base, body)
    elif not isinstance(body, Mapping):
        raise PatchError(f"a {fmt} body is an object")
    elif fmt == "manifest":
        out = _replaced(base, body)
    elif body.get(_PATCH) == "delete":
        return None
    elif is_built_in(str(obj.get("apiVersion") or "")):
        out = _merge_map(base, body, (), str(obj.get("kind") or ""))
    else:
        out = _merge_plain(base, body, ())
    if out is not None:
        if fmt != "manifest":
            # `data` holds the hidden keys now. The list of their names would bring back a key that the
            # patch took away.
            out.pop(REDACTED_KEYS_FIELD, None)
        _keep_identity(obj, out)
    return out


# ---------------------------------------------------------------- json-patch and manifests


def _hides(value: Any) -> bool:
    if isinstance(value, str):
        return REDACTED in value
    if isinstance(value, Mapping):
        return any(_hides(v) for v in value.values())
    return isinstance(value, list) and any(_hides(v) for v in value)


def _json_patch(document: dict[str, Any], ops: Any) -> dict[str, Any] | None:
    if not isinstance(ops, list):
        raise PatchError("a json-patch body is a list of operations")
    out: Any = document
    for number, op in enumerate(ops):
        name, path = op.get("op"), str(op.get("path") or "")
        try:
            if out is None and path != "":
                raise PatchError("an earlier operation removed the whole object")
            if name == "remove" and path == "":
                out = None
                continue
            if name == "test":
                actual = jsonpatch.resolve(out, jsonpatch.parse_pointer(path))
                if _hides(actual) and not jsonpatch.json_equal(actual, op.get("value")):
                    raise CannotSimulateError(f"the patch tests {path or '/'}, whose value KubePulse hides")
            out = jsonpatch.apply_one(out, op)
        except PatchError as exc:
            raise PatchError(f"operation {number} ({name} {path}): {exc}") from None
    if out is not None and not isinstance(out, dict):
        raise PatchError("the patch replaces the object with something that is not an object")
    return out


def _replaced(current: Mapping[str, Any], body: Mapping[str, Any]) -> dict[str, Any]:
    """The manifest as the new object. What a manifest does not say about `metadata` stays (uid,
    owner references, labels it leaves out), and so does `status`."""
    out: dict[str, Any] = _clean(body, directives=False)
    metadata = out.get("metadata")
    kept = current.get("metadata")
    out["metadata"] = {
        **(kept if isinstance(kept, dict) else {}),
        **(metadata if isinstance(metadata, dict) else {}),
    }
    if "status" in current:
        out["status"] = current["status"]
    if REDACTED_KEYS_FIELD in current:
        out[REDACTED_KEYS_FIELD] = current[REDACTED_KEYS_FIELD]
    return out


def _keep_identity(before: Mapping[str, Any], after: dict[str, Any]) -> None:
    """Refuse a result that would be another object."""
    stored, version = str(before.get("apiVersion") or ""), after.get("apiVersion")
    if not isinstance(version, str) or not version:
        raise PatchError("a patch cannot remove apiVersion from an object")
    if api_group(stored) in CALICO_GROUPS and api_group(version) in CALICO_GROUPS:
        after["apiVersion"] = stored  # one object served under two groups keeps its key
    old, new = before.get("metadata") or {}, after.get("metadata")
    new = new if isinstance(new, Mapping) else {}
    for label, a, b in (
        ("kind", before.get("kind"), after.get("kind")),
        ("metadata.name", old.get("name"), new.get("name")),
        ("metadata.namespace", old.get("namespace") or None, new.get("namespace") or None),
    ):
        if a != b:
            raise PatchError(f"a patch cannot change {label} of an object")


# ---------------------------------------------------------------- strategic merge (built-in kinds)


def _merge_key(name: str, parents: Sequence[str], kind: str) -> str | None:
    """The merge key of the list `name` below the field names `parents`, or None (an atomic list)."""
    parent = parents[-1] if parents else ""
    if name == "ports":
        if parent in CONTAINER_LISTS:
            return "containerPort"
        return "port" if kind == "Service" and tuple(parents) == ("spec",) else None
    if name == "secrets":
        return "name" if kind == "ServiceAccount" and not parents else None
    if name == "imagePullSecrets":
        return None if kind == "ServiceAccount" else "name"
    return MERGE_KEYS.get(name)


def _where(path: Sequence[str], *more: object) -> str:
    return jsonpatch.format_pointer([*path, *(str(m) for m in more)])


def _clean(value: Any, *, directives: bool = True) -> Any:
    """A value the object did not have yet: `null` members and `$` directives left out."""
    if isinstance(value, Mapping):
        return {
            str(k): _clean(v, directives=directives)
            for k, v in value.items()
            if v is not None and not (directives and str(k).startswith("$"))
        }
    if isinstance(value, list):
        kept = [
            v
            for v in value
            if not (directives and isinstance(v, Mapping) and v.get(_PATCH) in ("delete", "replace"))
        ]
        return [_clean(v, directives=directives) for v in kept]
    return copy.deepcopy(value)


def _merge_map(current: Any, change: Mapping[str, Any], path: tuple[str, ...], kind: str) -> dict[str, Any]:
    """`change` merged into the map `current`. `path` holds the field names above, list entries left out."""
    directive = change.get(_PATCH)
    if directive == "replace":
        replaced: dict[str, Any] = _clean({k: v for k, v in change.items() if k != _PATCH})
        return replaced
    if directive == "delete":
        return {}
    if directive is not None:
        raise PatchError(f"{_where(path, _PATCH)}: {directive!r} is not a strategic-merge directive")
    out: dict[str, Any] = dict(current) if isinstance(current, Mapping) else {}
    retained = change.get(_RETAIN)
    if isinstance(retained, list):
        out = {k: v for k, v in out.items() if k in retained}
    for raw, value in change.items():
        key = str(raw)
        if key == _RETAIN or key.startswith(_ORDER):
            continue  # the order of entries decides nothing here
        if key.startswith(_DELETE_PRIMITIVES):
            name = key.removeprefix(_DELETE_PRIMITIVES)
            if isinstance(out.get(name), list) and isinstance(value, list):
                out[name] = [v for v in out[name] if v not in value]
            continue
        if key.startswith("$"):
            raise PatchError(f"{_where(path, key)} is not a strategic-merge directive")
        if value is None:
            out.pop(key, None)
        elif isinstance(value, Mapping):
            existing = out.get(key)
            whole = (kind, (*path, key)) in REPLACED_MAPS
            out[key] = _merge_map(existing if not whole else {}, value, (*path, key), kind)
        elif isinstance(value, list):
            out[key] = _merge_list(out.get(key), value, path, key, kind)
        else:
            out[key] = value
    return out


def _merge_list(current: Any, change: list[Any], path: tuple[str, ...], name: str, kind: str) -> list[Any]:
    old = list(current) if isinstance(current, list) else []
    if name in MERGED_SETS:
        return old + [v for v in change if v not in old]
    merge_key = _merge_key(name, path, kind)
    if merge_key is None or not any(isinstance(v, Mapping) for v in change):
        atomic = merge_key is None or bool(change)
        return list(_clean(change)) if atomic else old  # an empty merge list changes nothing
    if any(isinstance(v, Mapping) and v.get(_PATCH) == "replace" for v in change):
        return list(_clean(change))
    for index, entry in enumerate(change):
        where = _where(path, name, index)
        if not isinstance(entry, Mapping):
            raise PatchError(f"{where} is not an object")
        key = entry.get(merge_key)
        if key is None:
            raise PatchError(f"{where} has no {merge_key}, so nothing says which entry it means")
        at = next((i for i, o in enumerate(old) if isinstance(o, Mapping) and o.get(merge_key) == key), None)
        if entry.get(_PATCH) == "delete":
            old = [o for o in old if not (isinstance(o, Mapping) and o.get(merge_key) == key)]
        elif at is None:
            old.append(_merge_map({}, entry, (*path, name), kind))
        else:
            old[at] = _merge_map(old[at], entry, (*path, name), kind)
    return old


# ---------------------------------------------------------------- plain merge patch (custom resources)


def _merge_plain(current: Any, change: Mapping[str, Any], path: tuple[str, ...]) -> dict[str, Any]:
    out: dict[str, Any] = dict(current) if isinstance(current, Mapping) else {}
    for raw, value in change.items():
        key = str(raw)
        if key.startswith("$"):
            raise PatchError(
                f"{_where(path, key)}: a custom resource has no strategic-merge directives, "
                "it takes a plain merge patch"
            )
        if value is None:
            out.pop(key, None)
        elif isinstance(value, Mapping):
            out[key] = _merge_plain(out.get(key), value, (*path, key))
        else:
            out[key] = _plain_value(value, (*path, key))
    return out


def _plain_value(value: Any, path: tuple[str, ...]) -> Any:
    """A list or scalar of a merge patch, taken whole; a directive inside it is refused."""
    if isinstance(value, Mapping):
        return _merge_plain({}, value, path)
    if isinstance(value, list):
        return [_plain_value(v, (*path, str(i))) for i, v in enumerate(value)]
    return copy.deepcopy(value)
