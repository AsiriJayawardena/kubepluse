"""Snapshot v1 format constants, object keys, canonical JSON lines and ids (docs/specs/data-formats.md §1).

Standard library only, and importable on Python 3.9+ (like `formats`, `reduce`, `nodefacts` and
`writer`): `testbed/snapshot.py` imports these modules with whatever `python3` the host has.
Never weaken the exclusion or allowlist constants without an ADR (data-formats §1, privacy rules).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Final

# ---------------------------------------------------------------- format strings

FORMAT_NAME: Final = "kubepulse-snapshot"
FORMAT_MAJOR: Final = 1
FORMAT: Final = f"{FORMAT_NAME}/v{FORMAT_MAJOR}"

NODEFACTS_FORMAT_NAME: Final = "kubepulse-nodefacts"
NODEFACTS_FORMAT_MAJOR: Final = 1
NODEFACTS_FORMAT: Final = f"{NODEFACTS_FORMAT_NAME}/v{NODEFACTS_FORMAT_MAJOR}"

# ---------------------------------------------------------------- directory layout

META_FILE: Final = "meta.json"
OBJECTS_FILE: Final = "objects.jsonl"
NODEFACTS_FILE: Final = "nodefacts.jsonl"
HELM_RELEASES_FILE: Final = "helm-releases.jsonl"

FIXTURE_META_FILE: Final = "meta.yaml"
FIXTURE_OBJECTS_FILE: Final = "objects.yaml"
FIXTURE_NODEFACTS_FILE: Final = "nodefacts.yaml"

SNAPSHOT_SOURCES: Final = ("kubectl", "client", "informer", "manifests", "fixture")
NODEFACTS_SOURCES: Final = ("agent", "kind-docker-exec", "vm-ssh", "fixture")

REDACTED: Final = "<redacted>"
REDACTED_KEYS_FIELD: Final = "kubepulseRedactedKeys"
LAST_APPLIED_ANNOTATION: Final = "kubectl.kubernetes.io/last-applied-configuration"
MANAGED_FIELDS_KEPT: Final = ("manager", "operation", "apiVersion", "time")

# ---------------------------------------------------------------- never collected

# Resource names as printed by `kubectl api-resources -o name` (plural[.group]). This is the
# `excluded_resources` list from data-formats §1, in the spec's order.
EXCLUDED_RESOURCES: Final[tuple[str, ...]] = (
    "secrets",
    "events",
    "events.events.k8s.io",
    "leases.coordination.k8s.io",
    "endpoints",
    "endpointslices.discovery.k8s.io",
    "controllerrevisions.apps",
    "componentstatuses",
    "remediationfixes.kubepulse.example.io",
)
# "Anything in metrics.k8s.io". Subgroups such as custom.metrics.k8s.io and external.metrics.k8s.io
# are metrics APIs too and are excluded as well.
EXCLUDED_API_GROUP: Final = "metrics.k8s.io"
# How the metrics exclusion appears in meta.json `excluded_resources` (a glob over `plural.group`).
EXCLUDED_API_GROUPS_PATTERN: Final = "*.metrics.k8s.io"
# Defense in depth: a resource whose plural is `secrets` is never requested, whatever its group.
EXCLUDED_PLURALS_ANY_GROUP: Final = frozenset({"secrets"})

# The same exclusions by (group, kind), for objects that a producer passes in anyway.
EXCLUDED_KINDS: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("", "Secret"),
        ("", "Event"),
        ("events.k8s.io", "Event"),
        ("coordination.k8s.io", "Lease"),
        ("", "Endpoints"),
        ("discovery.k8s.io", "EndpointSlice"),
        ("apps", "ControllerRevision"),
        ("", "ComponentStatus"),
        ("kubepulse.example.io", "RemediationFix"),
    }
)
# Defense in depth: an object of kind `Secret` is dropped whatever its group.
EXCLUDED_KINDS_ANY_GROUP: Final = frozenset({"Secret"})


def is_secret_kind(kind: str) -> bool:
    """Kinds dropped from every input, manifest files included (ADR-0008 keeps them excluded)."""
    return kind in EXCLUDED_KINDS_ANY_GROUP


def excluded_resources_for_meta() -> list[str]:
    """The `excluded_resources` value written to meta.json: the spec list plus the metrics groups."""
    return [*EXCLUDED_RESOURCES, EXCLUDED_API_GROUPS_PATTERN]


def _is_metrics_group(group: str) -> bool:
    return group == EXCLUDED_API_GROUP or group.endswith("." + EXCLUDED_API_GROUP)


def is_excluded_resource(resource: str) -> bool:
    """True if `resource` (`plural` or `plural.group`, as kubectl prints it) must never be requested."""
    name = resource.strip().lower()
    if name in EXCLUDED_RESOURCES:
        return True
    plural, _, group = name.partition(".")
    if plural in EXCLUDED_PLURALS_ANY_GROUP:
        return True
    return _is_metrics_group(group)


def is_excluded_kind(group: str, kind: str) -> bool:
    """True if an object of this API group and kind must never appear in a snapshot."""
    if kind in EXCLUDED_KINDS_ANY_GROUP or (group, kind) in EXCLUDED_KINDS:
        return True
    return _is_metrics_group(group)


# ---------------------------------------------------------------- ConfigMap allowlist

# ConfigMaps whose data is kept (data-formats §1). Everything else keeps metadata plus key names.
CONFIGMAP_ALLOWLIST: Final[frozenset[tuple[str, str]]] = frozenset(
    {
        ("kube-system", "kube-proxy"),
        ("kube-system", "kubeadm-config"),
        ("kube-system", "coredns"),
    }
)
# `kube-system/kubelet-config*`: kubelet-config, and the versioned kubelet-config-1.NN of older kubeadm.
CONFIGMAP_ALLOWLIST_PREFIXES: Final[tuple[tuple[str, str], ...]] = (("kube-system", "kubelet-config"),)
# CNI configs. The spec names them without a namespace. Decision (documented in the handoff and to be
# folded into data-formats §1): they match only in the namespaces where the CNIs install them, not in
# any namespace, so that a workload author cannot get arbitrary ConfigMap data collected by naming a
# ConfigMap `calico-config` in their own namespace (security-privacy threat model).
CNI_CONFIGMAP_NAMES: Final = frozenset({"calico-config", "cilium-config"})
CNI_CONFIGMAP_NAMESPACES: Final = frozenset({"kube-system", "calico-system", "cilium"})


def configmap_data_allowed(namespace: str, name: str) -> bool:
    """True if this ConfigMap's data and binaryData are kept in snapshots."""
    if (namespace, name) in CONFIGMAP_ALLOWLIST:
        return True
    if any(namespace == ns and name.startswith(prefix) for ns, prefix in CONFIGMAP_ALLOWLIST_PREFIXES):
        return True
    return name in CNI_CONFIGMAP_NAMES and namespace in CNI_CONFIGMAP_NAMESPACES


# The `redaction` block written to meta.json. The first three keys are the spec's; the last two
# record the other reductions that ran.
REDACTION_RECORD: Final[Mapping[str, Any]] = {
    "env_values": True,
    "configmap_data": "allowlist",
    "managed_fields": "reduced",
    "last_applied": "reduced",
    "nodefacts_flags": "redacted",
}
# Set in `meta.redaction` when manifest input kept never-collected objects as identities (ADR-0008).
MANIFEST_IDENTITIES_KEY: Final = "manifest_identities"

# ---------------------------------------------------------------- errors


class SnapshotError(Exception):
    """Base class for snapshot errors."""


class SnapshotFormatError(SnapshotError):
    """The input is not a well-formed snapshot."""


class UnsupportedFormatError(SnapshotError):
    """The input declares a format major version this reader does not know."""


class SnapshotIntegrityError(SnapshotError):
    """The content does not match the snapshot id recorded in meta.json."""


_FORMAT_RE = re.compile(r"^(?P<name>[a-z0-9-]+)/v(?P<major>[0-9]+)(?:\.[0-9]+)?$")


def check_format(value: object, expected_name: str, supported_major: int) -> str:
    """Validate a `format` string such as `kubepulse-snapshot/v1` and return it.

    Raises SnapshotFormatError for a malformed or foreign format and UnsupportedFormatError for an
    unknown major version. A minor suffix (`v1.2`) is accepted: minors only add fields.
    """
    if not isinstance(value, str):
        raise SnapshotFormatError(
            f"missing or non-string format (expected {expected_name}/v{supported_major})"
        )
    match = _FORMAT_RE.match(value)
    if match is None or match.group("name") != expected_name:
        raise SnapshotFormatError(
            f"unexpected format {value!r} (expected {expected_name}/v{supported_major})"
        )
    major = int(match.group("major"))
    if major != supported_major:
        raise UnsupportedFormatError(
            f"unsupported format {value!r}: this reader supports {expected_name}/v{supported_major}"
        )
    return value


# ---------------------------------------------------------------- object keys


def api_group(api_version: str) -> str:
    """`apps/v1` -> `apps`; `v1` -> `` (core)."""
    group, sep, _ = api_version.rpartition("/")
    return group if sep else ""


def key_parts(obj: Mapping[str, Any]) -> tuple[str, str, str, str]:
    """(group, kind, namespace, name) of a Kubernetes object; raises SnapshotFormatError if unkeyable."""
    api_version = obj.get("apiVersion")
    kind = obj.get("kind")
    metadata = obj.get("metadata")
    name = metadata.get("name") if isinstance(metadata, Mapping) else None
    namespace = metadata.get("namespace") if isinstance(metadata, Mapping) else None
    if not isinstance(api_version, str) or not api_version:
        raise SnapshotFormatError("object without apiVersion")
    if not isinstance(kind, str) or not kind:
        raise SnapshotFormatError("object without kind")
    if not isinstance(name, str) or not name:
        raise SnapshotFormatError(f"{kind} without metadata.name")
    if namespace is not None and not isinstance(namespace, str):
        raise SnapshotFormatError(f"{kind} {name}: metadata.namespace is not a string")
    return api_group(api_version), kind, namespace or "", name


def object_key(obj: Mapping[str, Any]) -> str:
    """`group/kind/namespace/name`, empty group for core, empty namespace for cluster-scoped objects."""
    return "/".join(key_parts(obj))


def object_sort_key(obj: Mapping[str, Any]) -> tuple[str, str, str, str]:
    """Sort order of objects.jsonl: (group, kind, namespace, name)."""
    return key_parts(obj)


# ---------------------------------------------------------------- canonical JSON lines and ids


def canonical_json(value: Any) -> str:
    """Sorted keys, compact separators, non-ASCII kept as UTF-8, NaN rejected."""
    try:
        text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        text.encode("utf-8")
    except UnicodeEncodeError:
        # Lone surrogates cannot be encoded as UTF-8; fall back to \u escapes for this value.
        text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return text


def dumps_line(value: Any) -> bytes:
    """One deterministic JSON line, UTF-8, terminated by a single `\\n`."""
    return (canonical_json(value) + "\n").encode("utf-8")


def snapshot_id(objects_bytes: bytes, nodefacts_bytes: bytes = b"") -> str:
    """First 16 hex chars of sha256(objects.jsonl bytes + nodefacts.jsonl bytes)."""
    return hashlib.sha256(objects_bytes + nodefacts_bytes).hexdigest()[:16]


SNAPSHOT_ID_RE: Final = re.compile(r"^[0-9a-f]{16}$")


def context_sha256_12(context: str) -> str:
    """First 12 hex chars of sha256(context name). The name itself is never written."""
    return hashlib.sha256(context.encode("utf-8")).hexdigest()[:12]


_MINOR_RE = re.compile(r"^v?(?P<major>[0-9]+)\.(?P<minor>[0-9]+)(?:[.+-].*)?$")


def minor_of(version: str | None) -> str | None:
    """`v1.23.17` -> `1.23`; `1.24` -> `1.24`; `v1.27.3-gke.100` -> `1.27`; anything else -> None."""
    if not version:
        return None
    match = _MINOR_RE.match(version.strip())
    if match is None:
        return None
    return f"{int(match.group('major'))}.{int(match.group('minor'))}"


def utc_now() -> str:
    """Current UTC time as `YYYY-MM-DDTHH:MM:SSZ`."""
    # timezone.utc, not datetime.UTC (3.11+): this module must import on Python 3.9.
    return datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: UP017
