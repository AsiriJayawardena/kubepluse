"""NodeFacts record `kubepulse-nodefacts/v1` (docs/specs/data-formats.md §2) and flag redaction.

Standard library only and importable on Python 3.9+ (no `slots=True` dataclasses), because
`testbed/snapshot.py` imports it with the host's `python3`. Unknown values are None (`null` in
JSON). An empty list means "known to be empty" (for example a worker node with no static pods);
None means "not collected".

Flag redaction keeps every flag **name** (`flag_removed` needs them) and replaces the **value** with
"<redacted>" when either:

- the flag name says the value is a key, certificate, token, password, secret, credential or
  kubeconfig, or it is an OIDC setting, an encryption-provider config or a webhook config file
  (`--*-key-file`, `--tls-cert-file`, `--client-ca-file`, `--*token*`, `--*password*`, `--oidc-*`,
  `--kubeconfig`, `--encryption-provider-config`, `--*webhook-config-file` and similar), or
- the value is path-like and points at a key, certificate or token (`*.key`, `*.pem`, `*.crt`,
  `/pki/`, `/secrets/`, `serviceaccount/token`, ...), or it looks like a JWT.

The same rules apply to the keys and string values of the kubelet config (camelCase keys are
split into words first, so `tlsPrivateKeyFile` and `clientCAFile` are caught).

`kubelet.flag_files` (optional) says where each kubelet flag comes from: one `FlagFile` per
`KUBELET_KUBEADM_ARGS` or `KUBELET_EXTRA_ARGS` assignment, whose flags concatenated in order are
`kubelet.flags`. The reader rejects a record where the two disagree. `to_dict` leaves the key out
while it is None (unknown), so records without provenance keep the bytes, and snapshots the ids,
they had before the field existed; an absent key reads back as None.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from kubepulse.snapshot.formats import (
    NODEFACTS_FORMAT,
    NODEFACTS_FORMAT_MAJOR,
    NODEFACTS_FORMAT_NAME,
    REDACTED,
    SnapshotFormatError,
    check_format,
)

# ---------------------------------------------------------------- redaction rules

# Name segments (split on - _ .) that mark a sensitive value.
_SENSITIVE_SEGMENTS = frozenset(
    {
        "key",
        "keys",
        "keyfile",
        "cert",
        "certs",
        "certfile",
        "certificate",
        "certificates",
        "cafile",
        "token",
        "tokens",
        "password",
        "passwd",
        "pwd",
        "pass",
        "apikey",
        "apikeys",
        "apikeyfile",
        "secret",
        "secrets",
        "credential",
        "credentials",
        "kubeconfig",
        # kubelet `staticPodURLHeader` and similar header maps can carry Authorization values.
        "header",
        "headers",
    }
)
# Whole-name patterns (on the kebab-case name without leading dashes).
_SENSITIVE_NAME_RE = re.compile(
    r"(^oidc-)|((^|-)ca-file$)|((^|-)ca-cert)|(auth-file$)|(encryption-provider-config)|(webhook-config-file$)"
)
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z0-9]|$|[^A-Za-z0-9])|[A-Z]?[a-z0-9]+|[A-Z]+")
# Path-like values that point at keys, certificates or tokens.
_SENSITIVE_PATH_RE = re.compile(
    r"(?i)("
    r"\.(key|pem|crt|cer|der|csr|p12|pfx|jks|keystore|token|jwt|kubeconfig)$"
    r"|(^|/)pki(/|$)"
    r"|(^|/)secrets?(/|$)"
    r"|(^|/)serviceaccount(/|$)"
    r"|(^|/)[^/]*(token|kubeconfig|password|passwd|credential|secret)[^/]*$"
    r"|(^|/)([^/]*[-_.])?key([-_.][^/]*)?$"
    r")"
)
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.")


def _kebab(name: str) -> str:
    """`--tls-private-key-file` -> `tls-private-key-file`; `tlsPrivateKeyFile` -> `tls-private-key-file`."""
    name = name.lstrip("-")
    if any(c.isupper() for c in name):
        name = "-".join(_CAMEL_RE.findall(name))
    return name.lower().replace("_", "-")


def is_sensitive_name(name: str) -> bool:
    """True if a flag or config key name says its value is a key, cert, token or other secret."""
    kebab = _kebab(name)
    if _SENSITIVE_NAME_RE.search(kebab):
        return True
    return any(segment in _SENSITIVE_SEGMENTS for segment in re.split(r"[-.]", kebab))


def _is_path_like(value: str) -> bool:
    if "://" in value and not value.startswith("file://"):
        return False
    return value.startswith(("/", "./", "../", "~/", "file://")) or "/" in value or "\\" in value


def is_sensitive_value(value: str) -> bool:
    """True if a value is a path to a key, cert or token file, or looks like a JWT."""
    if value == REDACTED:
        return False
    if _JWT_RE.search(value):
        return True
    for part in value.split(","):
        part = part.strip().replace("\\", "/")
        if part and _is_path_like(part) and _SENSITIVE_PATH_RE.search(part.rstrip("/")):
            return True
    return False


def redact_flag(flag: str) -> str:
    """Redact one `--name=value` item. Boolean flags and harmless values are returned unchanged."""
    if not flag.startswith("-"):
        return REDACTED if is_sensitive_value(flag) else flag
    name, sep, value = flag.partition("=")
    if not sep:
        return flag
    if value != REDACTED and (is_sensitive_name(name) or is_sensitive_value(value)):
        return f"{name}={REDACTED}"
    return flag


def redact_flags(flags: Iterable[str]) -> tuple[str, ...]:
    """Redact a flag list. Handles both `--name=value` and the two-item `--name value` form."""
    items = list(flags)
    out: list[str] = []
    for index, item in enumerate(items):
        previous = items[index - 1] if index > 0 else None
        if (
            not item.startswith("-")
            and previous is not None
            and previous.startswith("-")
            and "=" not in previous
            and is_sensitive_name(previous)
        ):
            out.append(REDACTED)
        else:
            out.append(redact_flag(item))
    return tuple(out)


def redact_flag_files(items: Sequence[FlagFile]) -> tuple[FlagFile, ...]:
    """Redact each item's flags with `redact_flags`, the rule `kubelet.flags` gets.

    The items are redacted as one list and cut back at the same places. For flags that start with
    `-` (all a collector keeps) that is the same as redacting each item alone; it also redacts a
    value that opens an item right after a sensitive flag in the two-item form ending the one
    before, as `kubelet.flags` would, and it keeps the items' flags equal to the redacted
    `kubelet.flags`."""
    joined = redact_flags(flag for item in items for flag in item.flags)
    out: list[FlagFile] = []
    start = 0
    for item in items:
        end = start + len(item.flags)
        out.append(replace(item, flags=joined[start:end]))
        start = end
    return tuple(out)


def joined_flags(items: Iterable[FlagFile]) -> tuple[str, ...]:
    """The items' flags concatenated in order: what `kubelet.flags` must be (data-formats §2)."""
    return tuple(flag for item in items for flag in item.flags)


def _redact_all_strings(value: Any) -> Any:
    if isinstance(value, str):
        return REDACTED
    if isinstance(value, Mapping):
        return {k: _redact_all_strings(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redact_all_strings(v) for v in value]
    return value


def redact_config(value: Any) -> Any:
    """Return a redacted copy of a kubelet config (or any config tree). Booleans and numbers stay."""
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for key, child in value.items():
            if isinstance(key, str) and is_sensitive_name(key):
                out[key] = _redact_all_strings(child)
            else:
                out[key] = redact_config(child)
        return out
    if isinstance(value, list):
        return [redact_config(v) for v in value]
    if isinstance(value, str) and is_sensitive_value(value):
        return REDACTED
    return value


def normalize_flags(tokens: Sequence[str]) -> list[str]:
    """Join the two-item `--name value` form into `--name=value`.

    A token that does not start with `-` directly after a flag without `=` is taken as that flag's
    value. Positional arguments that follow a boolean flag are misread as values; collectors only
    use this on component command lines, which kubeadm and kind write as `--name=value`.
    """
    out: list[str] = []
    for token in tokens:
        if out and not token.startswith("-") and out[-1].startswith("-") and "=" not in out[-1]:
            out[-1] = f"{out[-1]}={token}"
        else:
            out.append(token)
    return out


# ---------------------------------------------------------------- record model

FLAG_FILES_MISMATCH = "kubelet.flag_files: the items' flags, concatenated in order, must be kubelet.flags"


def _opt_str(data: Mapping[str, Any], key: str, where: str) -> str | None:
    value = data.get(key)
    if value is None or isinstance(value, str):
        return value
    raise SnapshotFormatError(f"{where}.{key}: expected a string or null, got {type(value).__name__}")


def _opt_int(data: Mapping[str, Any], key: str, where: str) -> int | None:
    value = data.get(key)
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    raise SnapshotFormatError(f"{where}.{key}: expected an integer or null")


def _opt_str_list(data: Mapping[str, Any], key: str, where: str) -> tuple[str, ...] | None:
    value = data.get(key)
    if value is None:
        return None
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return tuple(value)
    raise SnapshotFormatError(f"{where}.{key}: expected a list of strings or null")


def _opt_mapping(data: Mapping[str, Any], key: str, where: str) -> Mapping[str, Any]:
    value = data.get(key)
    if value is None:
        return {}
    if isinstance(value, Mapping):
        return value
    raise SnapshotFormatError(f"{where}.{key}: expected an object or null")


def _req_str(data: Mapping[str, Any], key: str, where: str) -> str:
    value = data.get(key)
    if isinstance(value, str) and value:
        return value
    raise SnapshotFormatError(f"{where}.{key}: expected a non-empty string")


def _opt_flag_files(data: Mapping[str, Any], key: str, where: str) -> tuple[FlagFile, ...] | None:
    """`kubelet.flag_files`: None when absent or null, else a list of `{file, var, flags}` objects."""
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, list):
        raise SnapshotFormatError(f"{where}.{key}: expected a list of objects or null")
    items: list[FlagFile] = []
    for index, item in enumerate(value):
        at = f"{where}.{key}[{index}]"
        if not isinstance(item, Mapping):
            raise SnapshotFormatError(f"{at}: expected an object")
        flags = item.get("flags")
        if not isinstance(flags, list) or not all(isinstance(f, str) for f in flags):
            raise SnapshotFormatError(f"{at}.flags: expected a list of strings")
        items.append(FlagFile(_req_str(item, "file", at), _req_str(item, "var", at), tuple(flags)))
    return tuple(items)


@dataclass(frozen=True)
class CgroupFacts:
    fs_type: str | None = None
    version: str | None = None


@dataclass(frozen=True)
class RuntimeFacts:
    name: str | None = None
    version: str | None = None


@dataclass(frozen=True)
class FlagFile:
    """One `KUBELET_KUBEADM_ARGS` or `KUBELET_EXTRA_ARGS` assignment the kubelet's flags come from.

    `file` is the path on the node (never a collector's mount prefix), `var` the variable name and
    `flags` that assignment's flags, normalized and redacted like `kubelet.flags` (data-formats §2).
    """

    file: str
    var: str
    flags: tuple[str, ...]


@dataclass(frozen=True)
class KubeletFacts:
    """The kubelet's version, config file and flags. `flag_files`, when known, says which env file
    assignment each flag comes from; its flags concatenated in order are `flags`, so it is None
    whenever `flags` is None (construction raises ValueError otherwise)."""

    version: str | None = None
    config: dict[str, Any] | None = None
    flags: tuple[str, ...] | None = None
    flag_files: tuple[FlagFile, ...] | None = None

    def __post_init__(self) -> None:
        if self.flag_files is not None and (
            self.flags is None or joined_flags(self.flag_files) != tuple(self.flags)
        ):
            raise ValueError(FLAG_FILES_MISMATCH)


@dataclass(frozen=True)
class StaticPodFacts:
    component: str | None = None
    image: str | None = None
    flags: tuple[str, ...] | None = None


@dataclass(frozen=True)
class CniFacts:
    config_files: tuple[str, ...] | None = None
    mtu: int | None = None


@dataclass(frozen=True)
class NodeFacts:
    """One node's facts (data-formats §2)."""

    node: str
    source: str
    collected_at: str | None = None
    cgroup: CgroupFacts = field(default_factory=CgroupFacts)
    runtime: RuntimeFacts = field(default_factory=RuntimeFacts)
    kernel: str | None = None
    os_image: str | None = None
    boot_id: str | None = None
    kubelet: KubeletFacts = field(default_factory=KubeletFacts)
    static_pods: tuple[StaticPodFacts, ...] | None = None
    cni: CniFacts = field(default_factory=CniFacts)
    kernel_modules: tuple[str, ...] | None = None

    def redacted(self) -> NodeFacts:
        """A copy with flag values and kubelet config values redacted. Idempotent."""
        flag_files = self.kubelet.flag_files
        kubelet = replace(
            self.kubelet,
            flags=redact_flags(self.kubelet.flags) if self.kubelet.flags is not None else None,
            config=redact_config(self.kubelet.config) if self.kubelet.config is not None else None,
            flag_files=redact_flag_files(flag_files) if flag_files is not None else None,
        )
        static_pods = (
            tuple(
                replace(pod, flags=redact_flags(pod.flags) if pod.flags is not None else None)
                for pod in self.static_pods
            )
            if self.static_pods is not None
            else None
        )
        return replace(self, kubelet=kubelet, static_pods=static_pods)

    def to_dict(self) -> dict[str, Any]:
        """The JSON form, with every key present and unknown values as None, except the optional
        `kubelet.flag_files`, which is left out while None (module docstring)."""
        kubelet: dict[str, Any] = {
            "version": self.kubelet.version,
            "config": self.kubelet.config,
            "flags": list(self.kubelet.flags) if self.kubelet.flags is not None else None,
        }
        if self.kubelet.flag_files is not None:
            kubelet["flag_files"] = [
                {"file": item.file, "var": item.var, "flags": list(item.flags)}
                for item in self.kubelet.flag_files
            ]
        return {
            "format": NODEFACTS_FORMAT,
            "node": self.node,
            "source": self.source,
            "collected_at": self.collected_at,
            "cgroup": {"fs_type": self.cgroup.fs_type, "version": self.cgroup.version},
            "runtime": {"name": self.runtime.name, "version": self.runtime.version},
            "kernel": self.kernel,
            "os_image": self.os_image,
            "boot_id": self.boot_id,
            "kubelet": kubelet,
            "static_pods": (
                [
                    {
                        "component": pod.component,
                        "image": pod.image,
                        "flags": list(pod.flags) if pod.flags is not None else None,
                    }
                    for pod in self.static_pods
                ]
                if self.static_pods is not None
                else None
            ),
            "cni": {
                "config_files": list(self.cni.config_files) if self.cni.config_files is not None else None,
                "mtu": self.cni.mtu,
            },
            "kernel_modules": list(self.kernel_modules) if self.kernel_modules is not None else None,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], *, default_source: str | None = None) -> NodeFacts:
        """Parse and type-check a record. Raises SnapshotFormatError or UnsupportedFormatError."""
        if not isinstance(data, Mapping):
            raise SnapshotFormatError("nodefacts record is not an object")
        if "format" in data:
            check_format(data["format"], NODEFACTS_FORMAT_NAME, NODEFACTS_FORMAT_MAJOR)
        node = data.get("node")
        if not isinstance(node, str) or not node:
            raise SnapshotFormatError("nodefacts record without node")
        where = f"nodefacts[{node}]"
        source = _opt_str(data, "source", where) or default_source
        if source is None:
            raise SnapshotFormatError(f"{where}: missing source")

        cgroup = _opt_mapping(data, "cgroup", where)
        runtime = _opt_mapping(data, "runtime", where)
        kubelet = _opt_mapping(data, "kubelet", where)
        cni = _opt_mapping(data, "cni", where)
        config = kubelet.get("config")
        if config is not None and not isinstance(config, Mapping):
            raise SnapshotFormatError(f"{where}.kubelet.config: expected an object or null")
        kubelet_flags = _opt_str_list(kubelet, "flags", f"{where}.kubelet")
        flag_files = _opt_flag_files(kubelet, "flag_files", f"{where}.kubelet")
        if flag_files is not None and (kubelet_flags is None or joined_flags(flag_files) != kubelet_flags):
            raise SnapshotFormatError(f"{where}.{FLAG_FILES_MISMATCH}")

        static_pods: tuple[StaticPodFacts, ...] | None = None
        raw_pods = data.get("static_pods")
        if raw_pods is not None:
            if not isinstance(raw_pods, list) or not all(isinstance(p, Mapping) for p in raw_pods):
                raise SnapshotFormatError(f"{where}.static_pods: expected a list of objects or null")
            static_pods = tuple(
                StaticPodFacts(
                    component=_opt_str(pod, "component", f"{where}.static_pods"),
                    image=_opt_str(pod, "image", f"{where}.static_pods"),
                    flags=_opt_str_list(pod, "flags", f"{where}.static_pods"),
                )
                for pod in raw_pods
            )

        return cls(
            node=node,
            source=source,
            collected_at=_opt_str(data, "collected_at", where),
            cgroup=CgroupFacts(
                fs_type=_opt_str(cgroup, "fs_type", f"{where}.cgroup"),
                version=_opt_str(cgroup, "version", f"{where}.cgroup"),
            ),
            runtime=RuntimeFacts(
                name=_opt_str(runtime, "name", f"{where}.runtime"),
                version=_opt_str(runtime, "version", f"{where}.runtime"),
            ),
            kernel=_opt_str(data, "kernel", where),
            os_image=_opt_str(data, "os_image", where),
            boot_id=_opt_str(data, "boot_id", where),
            kubelet=KubeletFacts(
                version=_opt_str(kubelet, "version", f"{where}.kubelet"),
                config=dict(config) if config is not None else None,
                flags=kubelet_flags,
                flag_files=flag_files,
            ),
            static_pods=static_pods,
            cni=CniFacts(
                config_files=_opt_str_list(cni, "config_files", f"{where}.cni"),
                mtu=_opt_int(cni, "mtu", f"{where}.cni"),
            ),
            kernel_modules=_opt_str_list(data, "kernel_modules", where),
        )


def parse_runtime_version(value: str | None) -> RuntimeFacts:
    """`containerd://1.7.24` -> RuntimeFacts(name="containerd", version="1.7.24")."""
    if not value:
        return RuntimeFacts()
    name, sep, version = value.partition("://")
    if not sep:
        return RuntimeFacts(name=None, version=value)
    return RuntimeFacts(name=name or None, version=version or None)
