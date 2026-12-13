"""Workload detection blocks: `component_version` params and `applies.when_detected`/`unless_detected`.

A `detect` block (data-formats §3.2, `$defs/detect`) is `{kind, namespace?, name? | name_regex?,
container?, image_regex?}`. `DetectSpec` parses and matches it for both users:
- `component_version.detect` needs `container` and `image_regex`, and the regex needs a named group
  `version` (`ComponentSpec`);
- `applies.when_detected` and `applies.unless_detected` need neither, and the regex needs no group
  (`applicability`).

`DetectSpec.from_block` validates everything once, so a malformed entry is a KB `params` problem when
the KB loads (`kubepulse kb validate`), never an analysis-time surprise:
- `name` and `name_regex` are mutually exclusive;
- `name_regex` and `image_regex` must compile;
- `component_version` additionally needs `container` and an `image_regex` with a `version` group, every
  `supported[].versions` must parse as a range, and each `k8s` minor may appear once.

Matching:
- `detect.kind` is an `apps` workload (Deployment, DaemonSet, StatefulSet); `namespace` and `name`
  compare exactly; `name_regex` is an unanchored search, like the `regex` predicate (anchor it with
  `^...$` to match the whole name).
- With `container`, the container is the one in `spec.template.spec.containers` whose `name` equals it.
  Without it, every container is considered.
- `image_regex` is an unanchored search over the image. For `component_version` its `version` group is
  parsed as a version, and a digest-only image (`repo@sha256:...`, no tag) never reaches the regex: it
  has no version to read. For applicability the regex is searched in the image as written.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.graph.graph import ContextGraph
from kubepulse.graph.model import ObjectRef
from kubepulse.prechange.semver import SemverError, Version, VersionRange, parse_range, try_parse_version

WORKLOAD_GROUP: Final = "apps"
VERSION_GROUP: Final = "version"


class ComponentParamsError(ValueError):
    """Malformed `component_version` params or `detect` block."""


def _compile(pattern: Any, what: str) -> re.Pattern[str]:
    if not isinstance(pattern, str) or not pattern:
        raise ComponentParamsError(f"{what}: expected a non-empty regular expression")
    try:
        return re.compile(pattern)
    except re.error as exc:
        raise ComponentParamsError(f"{what}: invalid regex {pattern!r}: {exc}") from exc


def is_digest_only(image: str) -> bool:
    """`repo@sha256:...` with no `:tag` on the last path segment before the `@`."""
    if "@" not in image:
        return False
    name = image.split("@", 1)[0]
    return ":" not in name.rsplit("/", 1)[-1]


def _containers(obj: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    spec: Any = obj
    for part in ("spec", "template", "spec"):
        spec = spec.get(part) if isinstance(spec, Mapping) else None
    containers = spec.get("containers") if isinstance(spec, Mapping) else None
    if not isinstance(containers, list):
        return []
    return [c for c in containers if isinstance(c, Mapping)]


@dataclass(frozen=True)
class DetectSpec:
    """A parsed `detect` block."""

    kind: str
    namespace: str | None = None
    name: str | None = None
    name_regex: re.Pattern[str] | None = None
    container: str | None = None
    image_regex: re.Pattern[str] | None = None

    @classmethod
    def from_block(
        cls, detect: Any, *, where: str = "detect", require_version_regex: bool = False
    ) -> DetectSpec:
        """Parse and validate a block. `require_version_regex` is the `component_version` form: a
        `container` and an `image_regex` with a named group `version` are mandatory."""
        if not isinstance(detect, Mapping):
            raise ComponentParamsError(f"{where}: expected an object")
        if detect.get("name") is not None and detect.get("name_regex") is not None:
            raise ComponentParamsError(f"{where}: set name or name_regex, not both")
        image_regex: re.Pattern[str] | None = None
        if require_version_regex or detect.get("image_regex") is not None:
            image_regex = _compile(detect.get("image_regex"), f"{where}.image_regex")
        if require_version_regex and image_regex is not None and VERSION_GROUP not in image_regex.groupindex:
            raise ComponentParamsError(
                f"{where}.image_regex {image_regex.pattern!r} has no named group (?P<version>...)"
            )
        name_regex = (
            _compile(detect["name_regex"], f"{where}.name_regex")
            if detect.get("name_regex") is not None
            else None
        )
        return cls(
            kind=str(detect.get("kind") or ""),
            namespace=str(detect["namespace"]) if detect.get("namespace") is not None else None,
            name=str(detect["name"]) if detect.get("name") is not None else None,
            name_regex=name_regex,
            container=str(detect["container"]) if detect.get("container") is not None else None,
            image_regex=image_regex,
        )

    def matches_workload(self, ref: ObjectRef) -> bool:
        """Kind, namespace and name (the object's containers are not looked at)."""
        if ref.group != WORKLOAD_GROUP or ref.kind != self.kind:
            return False
        if self.namespace is not None and ref.namespace != self.namespace:
            return False
        if self.name is not None and ref.name != self.name:
            return False
        return self.name_regex is None or self.name_regex.search(ref.name) is not None

    def images(self, obj: Mapping[str, Any]) -> list[Any]:
        """Images of the containers named `container` (normally at most one); every container without it."""
        return [c.get("image") for c in _containers(obj) if self.container in (None, c.get("name"))]

    def matches(self, ref: ObjectRef, obj: Mapping[str, Any]) -> bool:
        """The full applicability match: workload identity, then `container` and `image_regex`."""
        if not self.matches_workload(ref):
            return False
        if self.container is None and self.image_regex is None:
            return True
        for image in self.images(obj):
            if self.container is not None and self.image_regex is None:
                return True
            if self.image_regex is not None and isinstance(image, str) and self.image_regex.search(image):
                return True
        return False

    def describe(self) -> str:
        parts = [self.kind]
        if self.namespace is not None:
            parts.append(f"namespace={self.namespace}")
        if self.name is not None:
            parts.append(f"name={self.name}")
        if self.name_regex is not None:
            parts.append(f"name_regex={self.name_regex.pattern}")
        if self.container is not None:
            parts.append(f"container={self.container}")
        if self.image_regex is not None:
            parts.append(f"image_regex={self.image_regex.pattern}")
        return " ".join(parts)


def parse_applicability(
    when_detected: Any, unless_detected: Any
) -> tuple[DetectSpec | None, DetectSpec | None]:
    """Parse `applies.when_detected` / `applies.unless_detected` (None when absent)."""
    when = (
        DetectSpec.from_block(when_detected, where="applies.when_detected")
        if when_detected is not None
        else None
    )
    unless = (
        DetectSpec.from_block(unless_detected, where="applies.unless_detected")
        if unless_detected is not None
        else None
    )
    return when, unless


def not_applicable_reason(
    when: DetectSpec | None, unless: DetectSpec | None, graph: ContextGraph
) -> str | None:
    """Why the entry does not apply to this cluster, or None when it does (data-formats §3.2).

    `when_detected` with no matching workload, or `unless_detected` with one. The reason names the
    condition and, for `unless_detected`, the first matching workload in key order (deterministic).
    """
    if when is None and unless is None:
        return None
    if when is not None and _first_match(when, graph) is None:
        return f"when_detected: no workload matches {when.describe()}"
    if unless is not None:
        key = _first_match(unless, graph)
        if key is not None:
            ref = graph.refs[key]
            label = f"{ref.kind}/{ref.namespace}/{ref.name}" if ref.namespace else f"{ref.kind}/{ref.name}"
            return f"unless_detected: {label} matches {unless.describe()}"
    return None


def _first_match(spec: DetectSpec, graph: ContextGraph) -> str | None:
    found: str | None = None
    for key, obj in graph.by_key.items():
        if (found is None or key < found) and spec.matches(graph.refs[key], obj):
            found = key
    return found


@dataclass(frozen=True)
class Extracted:
    """The version read from one image: `version` is None when it could not be read (see `detail`)."""

    text: str | None
    version: Version | None
    detail: str = ""


@dataclass(frozen=True)
class ComponentSpec:
    component: str
    detect: DetectSpec
    supported: Mapping[str, VersionRange]

    @classmethod
    def from_params(cls, params: Mapping[str, Any]) -> ComponentSpec:
        detect = DetectSpec.from_block(params.get("detect"), require_version_regex=True)
        supported: dict[str, VersionRange] = {}
        rows = params.get("supported")
        if not isinstance(rows, list) or not rows:
            raise ComponentParamsError("supported: expected a non-empty list")
        for i, row in enumerate(rows):
            if not isinstance(row, Mapping) or not isinstance(row.get("k8s"), str):
                raise ComponentParamsError(f"supported[{i}]: expected {{k8s, versions}}")
            k8s = row["k8s"]
            if k8s in supported:
                raise ComponentParamsError(f"supported[{i}]: Kubernetes {k8s} has more than one row")
            try:
                supported[k8s] = parse_range(str(row.get("versions") or ""))
            except SemverError as exc:
                raise ComponentParamsError(f"supported[{i}].versions: {exc}") from exc
        return cls(component=str(params.get("component") or ""), detect=detect, supported=supported)

    @property
    def container(self) -> str:
        return self.detect.container or ""

    @property
    def container_field(self) -> str:
        return f"spec.template.spec.containers[{self.container}].image"

    def matches_workload(self, ref: ObjectRef) -> bool:
        return self.detect.matches_workload(ref)

    def images(self, obj: Mapping[str, Any]) -> list[Any]:
        """Images of the containers named `container` (normally at most one)."""
        return self.detect.images(obj)

    def extract(self, image: Any) -> Extracted:
        regex = self.detect.image_regex
        if regex is None:  # never: from_params requires it
            return Extracted(None, None, "detect.image_regex is not set")
        if not isinstance(image, str) or not image:
            return Extracted(None, None, f"container {self.container} has no image")
        if is_digest_only(image):
            return Extracted(
                None, None, f"image {image!r} is pinned by digest only, so it has no version tag"
            )
        match = regex.search(image)
        text = match.group(VERSION_GROUP) if match is not None else None
        if text is None:
            return Extracted(None, None, f"image {image!r} does not match image_regex {regex.pattern!r}")
        version = try_parse_version(text)
        if version is None:
            return Extracted(text, None, f"{text!r} read from image {image!r} is not a semantic version")
        return Extracted(text, version)
