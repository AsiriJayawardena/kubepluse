"""Privacy and reduction rules for snapshot objects (docs/specs/data-formats.md §1).

Standard library only. Every producer runs objects through `reduce_objects` before anything is
written to disk, and the writer runs it again (it is idempotent), so a producer bug cannot leak:

- Secrets, Events, Leases, Endpoints, EndpointSlices, ControllerRevisions, ComponentStatuses and
  anything in metrics.k8s.io are dropped, including inside `List` objects (nested lists too).
- ConfigMap `data` and `binaryData` survive only for the allowlist; other ConfigMaps keep their
  metadata plus `kubepulseRedactedKeys: [sorted key names]`.
- Every literal `env[].value` becomes "<redacted>"; `valueFrom` stays. The walk is generic: any
  `env` list of name/value entries anywhere in the object, which covers `containers`,
  `initContainers` and `ephemeralContainers` in Pods, workload templates, CronJob job templates and
  CRD pod templates (and step-style CRDs such as Tekton `steps[].env`).
- Argo CD Applications and ApplicationSets and Flux Kustomizations and GitRepositories are cut to an
  allowlist (`_GITOPS_ALLOW`): inline Helm values, parameters, plugin env, patches and Flux
  `postBuild.substitute` values never reach the cache; `kubepulseReduced` lists what was removed.
  Repository URLs (`repoURL`, Flux `spec.url`) lose their user info for any scheme, up to the last
  `@` before the path (`strip_url_credentials`).
- `metadata.managedFields` keeps only `{manager, operation, apiVersion, time}` per entry.
- `kubectl.kubernetes.io/last-applied-configuration` becomes the JSON string `{"apiVersion","kind"}`.

Manifest input (ADR-0008): with `manifest_identities=True`, used only for objects read from manifest
files (`--from-manifests`, a fixture's `manifests/`), an object of a never-collected kind other than
Secret is kept as its identity `{apiVersion, kind, metadata: {name, namespace}}` instead of being
dropped. Secrets in any group are still dropped. Live collection and snapshot directories never set it.

Never weaken these rules without an ADR.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from kubepulse.snapshot.formats import (
    LAST_APPLIED_ANNOTATION,
    MANAGED_FIELDS_KEPT,
    REDACTED,
    REDACTED_KEYS_FIELD,
    api_group,
    canonical_json,
    configmap_data_allowed,
    is_excluded_kind,
    is_secret_kind,
)

UNIDENTIFIED = "unidentified"


@dataclass
class ReductionResult:
    """Reduced objects plus what was dropped, keyed by `group/kind` (or `unidentified`)."""

    objects: list[dict[str, Any]] = field(default_factory=list)
    dropped: dict[str, int] = field(default_factory=dict)
    identities: int = 0  # never-collected manifest objects kept as identities only (ADR-0008)

    def warnings(self) -> list[str]:
        """Human-readable, deterministic warnings about dropped input."""
        return [
            f"dropped {count} {what} object(s) during reduction"
            for what, count in sorted(self.dropped.items())
        ]


def _is_list(obj: Mapping[str, Any]) -> bool:
    kind = obj.get("kind")
    items = obj.get("items")
    if not isinstance(kind, str) or not isinstance(items, list):
        return False
    return kind == "List" or (kind.endswith("List") and "spec" not in obj)


def flatten(objs: Iterable[Any]) -> Iterator[Any]:
    """Expand `List` and typed `<Kind>List` objects (recursively) into their items.

    Items of a typed list (for example a raw `SecretList` API response) may lack `kind` and
    `apiVersion`; they inherit them from the list so the exclusion rules still see them.
    """
    for obj in objs:
        if isinstance(obj, Mapping) and _is_list(obj):
            list_kind = obj["kind"]
            list_api_version = obj.get("apiVersion")
            item_kind = list_kind[: -len("List")] if list_kind != "List" else None
            items: list[Any] = []
            for item in obj["items"]:
                if isinstance(item, Mapping):
                    item = dict(item)
                    if "kind" not in item and item_kind:
                        item["kind"] = item_kind
                    if "apiVersion" not in item and isinstance(list_api_version, str) and item_kind:
                        item["apiVersion"] = list_api_version
                items.append(item)
            yield from flatten(items)
        else:
            yield obj


def _identity(obj: Mapping[str, Any]) -> tuple[str, str] | None:
    api_version = obj.get("apiVersion")
    kind = obj.get("kind")
    metadata = obj.get("metadata")
    if not isinstance(api_version, str) or not api_version or not isinstance(kind, str) or not kind:
        return None
    if not isinstance(metadata, Mapping) or not isinstance(metadata.get("name"), str):
        return None
    return api_group(api_version), kind


def _reduce_managed_fields(metadata: dict[str, Any]) -> None:
    if "managedFields" not in metadata:
        return
    entries = metadata["managedFields"]
    if not isinstance(entries, list):
        del metadata["managedFields"]
        return
    metadata["managedFields"] = [
        {k: entry[k] for k in MANAGED_FIELDS_KEPT if k in entry}
        for entry in entries
        if isinstance(entry, Mapping)
    ]


def reduce_last_applied(value: object) -> str:
    """Reduce a last-applied-configuration annotation value to `{"apiVersion","kind"}` (JSON string)."""
    api_version: Any = None
    kind: Any = None
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            parsed = None
        if isinstance(parsed, Mapping):
            api_version = parsed.get("apiVersion") if isinstance(parsed.get("apiVersion"), str) else None
            kind = parsed.get("kind") if isinstance(parsed.get("kind"), str) else None
    return canonical_json({"apiVersion": api_version, "kind": kind})


def _reduce_annotations(metadata: dict[str, Any]) -> None:
    annotations = metadata.get("annotations")
    if isinstance(annotations, dict) and LAST_APPLIED_ANNOTATION in annotations:
        annotations[LAST_APPLIED_ANNOTATION] = reduce_last_applied(annotations[LAST_APPLIED_ANNOTATION])


def _reduce_configmap(obj: dict[str, Any], namespace: str, name: str) -> None:
    if configmap_data_allowed(namespace, name):
        return
    keys: set[str] = set()
    previous = obj.get(REDACTED_KEYS_FIELD)
    if isinstance(previous, list):
        keys.update(k for k in previous if isinstance(k, str))
    for data_field in ("data", "binaryData"):
        data = obj.pop(data_field, None)
        if isinstance(data, Mapping):
            keys.update(str(k) for k in data)
    obj[REDACTED_KEYS_FIELD] = sorted(keys)


def redact_env(value: Any) -> None:
    """In place: every literal `value` in any `env` list of name/value entries becomes "<redacted>"."""
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "env" and isinstance(child, list):
                for entry in child:
                    if isinstance(entry, dict) and "value" in entry:
                        entry["value"] = REDACTED
            redact_env(child)
    elif isinstance(value, list):
        for child in value:
            redact_env(child)


_ATOMS: Any = (str, int, float, bool, type(None))


def _copy_redacting(value: Any) -> Any:
    """`copy.deepcopy` followed by `redact_env`, in one walk over JSON-shaped data.

    The result is equal to the two-step form: an `env` entry's copied `value` is replaced after the
    copy, so whatever the literal held is dropped, as `redact_env` drops it before walking into the
    entry. Containers are copied as plain dicts and lists (what `deepcopy` gives for them); any other
    type (a `datetime` from YAML, say) is passed to `deepcopy`.
    """
    kind = type(value)
    if kind is dict:
        out: dict[Any, Any] = {}
        for key, child in value.items():
            copied = _copy_redacting(child)
            if key == "env" and isinstance(copied, list):
                for entry in copied:
                    if isinstance(entry, dict) and "value" in entry:
                        entry["value"] = REDACTED
            out[key] = copied
        return out
    if kind is list:
        return [_copy_redacting(child) for child in value]
    if kind in _ATOMS:
        return value
    if isinstance(value, dict | list):  # subclasses: keep deepcopy's exact behaviour
        copied = copy.deepcopy(value)
        redact_env(copied)
        return copied
    return copy.deepcopy(value)


REDUCED_FIELD = "kubepulseReduced"
_KEEP: Any = True
_ARGO_SOURCE: Any = {
    "repoURL": _KEEP,
    "path": _KEEP,
    "targetRevision": _KEEP,
    "chart": _KEEP,
    "ref": _KEEP,
    "helm": {"valueFiles": _KEEP},
}
# Allowlists (a dict is a mapping to prune, a one-item list prunes each item, True keeps the value).
_GITOPS_ALLOW: dict[tuple[str, str], Any] = {
    ("argoproj.io", "Application"): {
        "apiVersion": _KEEP,
        "kind": _KEEP,
        "metadata": _KEEP,
        "spec": {
            "project": _KEEP,
            "source": _ARGO_SOURCE,
            "sources": [_ARGO_SOURCE],
            "destination": _KEEP,
        },
        "status": {
            "sync": {"status": _KEEP, "revision": _KEEP, "revisions": _KEEP},
            "resources": [
                {"group": _KEEP, "version": _KEEP, "kind": _KEEP, "namespace": _KEEP, "name": _KEEP}
            ],
        },
    },
    # ApplicationSet generators and templates can carry inline values: identity and metadata only.
    ("argoproj.io", "ApplicationSet"): {"apiVersion": _KEEP, "kind": _KEEP, "metadata": _KEEP},
    ("kustomize.toolkit.fluxcd.io", "Kustomization"): {
        "apiVersion": _KEEP,
        "kind": _KEEP,
        "metadata": _KEEP,
        "spec": {
            "path": _KEEP,
            "sourceRef": _KEEP,
            "targetNamespace": _KEEP,
            "prune": _KEEP,
            "suspend": _KEEP,
            "interval": _KEEP,
            "dependsOn": _KEEP,
            "postBuild": {"substitute": _KEEP, "substituteFrom": _KEEP},
        },
        "status": {"lastAppliedRevision": _KEEP, "lastAttemptedRevision": _KEEP, "inventory": _KEEP},
    },
    ("source.toolkit.fluxcd.io", "GitRepository"): {
        "apiVersion": _KEEP,
        "kind": _KEEP,
        "metadata": _KEEP,
        "spec": {
            "url": _KEEP,
            "ref": _KEEP,
            "secretRef": {"name": _KEEP},
            "interval": _KEEP,
            "suspend": _KEEP,
        },
        "status": {"artifact": {"revision": _KEEP}},
    },
}


def _prune(value: Any, allow: Any, path: str, dropped: set[str]) -> Any:
    if allow is _KEEP:
        return value
    if isinstance(allow, list):
        if not isinstance(value, list):
            dropped.add(path)
            return None
        return [_prune(item, allow[0], f"{path}[]", dropped) for item in value]
    if not isinstance(value, dict):
        dropped.add(path)
        return None
    out: dict[str, Any] = {}
    for key in sorted(value):
        child = f"{path}.{key}" if path else str(key)
        if key in allow:
            out[key] = _prune(value[key], allow[key], child, dropped)
        else:
            dropped.add(child)
    return out


_URL_SCHEME = re.compile(r"^([a-z][a-z0-9+.-]*://)(.*)$", re.IGNORECASE | re.DOTALL)
_HOST_PORT = re.compile(r"^(?:\[[^\]]*\]|[^:\[\]@]*)(?::\d*)?$")
_PLAIN_USER = re.compile(r"^[A-Za-z0-9._-]+$")


def strip_url_credentials(url: Any) -> Any:
    """A Git or chart repository URL without credentials (data-formats §1, GitOps objects).

    - `scheme://user:pass@host/x` (any scheme: https, http, ssh, oci, git, ...) -> `scheme://host/x`.
      The user info runs to the **last** `@` before the first `/`, as Go's `net/url` (Argo CD, Flux)
      splits it, so `https://bot:pa@ss@host/x` keeps nothing of the password.
    - A malformed authority (a password holding an unescaped `/`: `https://u:pa/ss@host/x`) is cut
      through the last `@` as well: the tools cannot use it, but it is still a secret.
    - scp-like `user@host:path` keeps a plain user name (`git@github.com:org/repo`) and drops any
      other user info (`bot:pass@host:path` -> `host:path`); the same holds for any other value
      without a scheme that has an `@` before its first `/`.
    Anything else is returned unchanged. Idempotent."""
    if not isinstance(url, str) or "@" not in url:
        return url
    scheme = _URL_SCHEME.match(url)
    if scheme is not None:
        prefix, rest = scheme.groups()
        authority, slash, tail = rest.partition("/")
        if "@" in authority:
            return prefix + authority.rsplit("@", 1)[1] + slash + tail
        if not _HOST_PORT.match(authority) and "@" in tail:
            return prefix + rest.rsplit("@", 1)[1]
        return url
    head, slash, tail = url.partition("/")
    if "@" not in head:
        return url
    user, host = head.rsplit("@", 1)
    if _PLAIN_USER.match(user):
        return url
    return host + slash + tail


def _reduce_gitops(reduced: dict[str, Any], group: str, kind: str) -> None:
    """Keep only what GitOps mapping needs of Argo CD and Flux objects (inline values can be secrets)."""
    allow = _GITOPS_ALLOW.get((group, kind))
    if allow is None:
        return
    dropped: set[str] = set()
    previous = reduced.pop(REDUCED_FIELD, None)
    result = _prune(reduced, allow, "", dropped)
    metadata = result["metadata"]
    annotations = metadata.get("annotations")
    if isinstance(annotations, dict) and annotations.pop(LAST_APPLIED_ANNOTATION, None) is not None:
        dropped.add(f"metadata.annotations[{LAST_APPLIED_ANNOTATION}]")
        if not annotations:
            del metadata["annotations"]
    spec = result.get("spec")
    if isinstance(spec, dict):
        sources: list[Any] = []
        if isinstance(spec.get("source"), dict):
            sources.append(spec["source"])
        if isinstance(spec.get("sources"), list):
            sources += [s for s in spec["sources"] if isinstance(s, dict)]
        for source in sources:
            if "repoURL" in source:
                source["repoURL"] = strip_url_credentials(source["repoURL"])
        if group == "source.toolkit.fluxcd.io" and "url" in spec:
            spec["url"] = strip_url_credentials(spec["url"])
        substitute = (spec.get("postBuild") or {}).get("substitute")
        if isinstance(substitute, dict):
            if any(v != REDACTED for v in substitute.values()):
                dropped.add("spec.postBuild.substitute[values]")
            spec["postBuild"]["substitute"] = dict.fromkeys(sorted(substitute), REDACTED)
    marks = set(dropped)
    if isinstance(previous, list):
        marks.update(m for m in previous if isinstance(m, str))
    reduced.clear()
    reduced.update(result)
    if marks:
        reduced[REDUCED_FIELD] = sorted(marks)


def identity_only(obj: Mapping[str, Any]) -> dict[str, Any]:
    """`{apiVersion, kind, metadata: {name, namespace}}` of a keyable object (ADR-0008)."""
    metadata = obj["metadata"]
    kept: dict[str, Any] = {"name": metadata["name"]}
    namespace = metadata.get("namespace")
    if isinstance(namespace, str) and namespace:
        kept["namespace"] = namespace
    return {"apiVersion": obj["apiVersion"], "kind": obj["kind"], "metadata": kept}


def is_identity_only(obj: Mapping[str, Any]) -> bool:
    """An object of a never-collected kind (other than Secret) that manifest input keeps as identity."""
    identity = _identity(obj)
    if identity is None:
        return False
    group, kind = identity
    return is_excluded_kind(group, kind) and not is_secret_kind(kind)


def reduce_object(obj: Mapping[str, Any], *, manifest_identities: bool = False) -> dict[str, Any] | None:
    """Reduce one (non-List) object. Returns None if it must not be collected or cannot be keyed.

    With `manifest_identities` (manifest input only, ADR-0008), a never-collected kind other than
    Secret becomes its identity instead of None. The input is not modified.
    """
    identity = _identity(obj)
    if identity is None:
        return None
    group, kind = identity
    if is_excluded_kind(group, kind):
        if manifest_identities and not is_secret_kind(kind):
            return identity_only(obj)
        return None
    # One walk copies and redacts env literals: equal to deepcopy then redact_env, about twice as
    # fast. A self-referencing document raises RecursionError, as redact_env always did.
    reduced: dict[str, Any] = _copy_redacting(dict(obj))
    metadata: dict[str, Any] = reduced["metadata"]
    _reduce_managed_fields(metadata)
    _reduce_annotations(metadata)
    if group == "" and kind == "ConfigMap":
        namespace = metadata.get("namespace")
        _reduce_configmap(reduced, namespace if isinstance(namespace, str) else "", metadata["name"])
    _reduce_gitops(reduced, group, kind)
    return reduced


def drop_label(obj: Any) -> str | None:
    """What `reduce_objects` counts `obj` as when reduction drops it (`group/kind`, or `unidentified`
    for anything it cannot key), or None when `reduce_object` keeps it. Live collection only: no
    manifest identities. Copies nothing (`snapshot.stream` orders references with it)."""
    identity = _identity(obj) if isinstance(obj, Mapping) else None
    if identity is None:
        return UNIDENTIFIED
    if is_excluded_kind(*identity):
        return f"{identity[0]}/{identity[1]}"
    return None


def reduce_objects(objs: Iterable[Any], *, manifest_identities: bool = False) -> ReductionResult:
    """Flatten Lists and reduce every object, recording what was dropped. Idempotent.

    `manifest_identities` is for manifest input only (ADR-0008); see `reduce_object`.
    """
    result = ReductionResult()
    for obj in flatten(objs):
        identity = _identity(obj) if isinstance(obj, Mapping) else None
        reduced = (
            reduce_object(obj, manifest_identities=manifest_identities) if isinstance(obj, Mapping) else None
        )
        if reduced is None:
            what = f"{identity[0]}/{identity[1]}" if identity else UNIDENTIFIED
            result.dropped[what] = result.dropped.get(what, 0) + 1
            continue
        if manifest_identities and is_identity_only(reduced):
            result.identities += 1
        result.objects.append(reduced)
    return result
