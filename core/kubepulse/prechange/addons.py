"""`component_version` params: workload detection, image-version extraction and the support table.

Params (data-formats §3.2): `component`, `detect{kind, namespace?, name? or name_regex?, container,
image_regex}` and `supported[{k8s, versions}]`, where `versions` is a range
(`kubepulse.prechange.semver.parse_range`).

`ComponentSpec.from_params` validates everything once, so a malformed entry is a KB `params`
problem when the KB loads (`kubepulse kb validate`), never an analysis-time surprise:
- `name` and `name_regex` are mutually exclusive;
- `name_regex` and `image_regex` must compile, and `image_regex` needs a named group `version`;
- every `versions` must parse as a range, and each `k8s` minor may appear once.

Matching:
- `detect.kind` is an `apps` workload (Deployment, DaemonSet, StatefulSet); `namespace` and `name`
  compare exactly; `name_regex` is an unanchored search, like the `regex` predicate (anchor it with
  `^...$` to match the whole name).
- The container is the one in `spec.template.spec.containers` whose `name` equals `detect.container`.
- `image_regex` is an unanchored search over the image; its `version` group is parsed as a version.
  A digest-only image (`repo@sha256:...`, no tag) never reaches the regex: it has no version to read.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

from kubepulse.graph.model import ObjectRef
from kubepulse.prechange.semver import SemverError, Version, VersionRange, parse_range, try_parse_version

WORKLOAD_GROUP: Final = "apps"
VERSION_GROUP: Final = "version"


class ComponentParamsError(ValueError):
    """Malformed `component_version` params."""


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


@dataclass(frozen=True)
class Extracted:
    """The version read from one image: `version` is None when it could not be read (see `detail`)."""

    text: str | None
    version: Version | None
    detail: str = ""


@dataclass(frozen=True)
class ComponentSpec:
    component: str
    kind: str
    container: str
    image_regex: re.Pattern[str]
    supported: Mapping[str, VersionRange]
    namespace: str | None = None
    name: str | None = None
    name_regex: re.Pattern[str] | None = None

    @classmethod
    def from_params(cls, params: Mapping[str, Any]) -> ComponentSpec:
        detect = params.get("detect")
        if not isinstance(detect, Mapping):
            raise ComponentParamsError("detect: expected an object")
        if detect.get("name") is not None and detect.get("name_regex") is not None:
            raise ComponentParamsError("detect: set name or name_regex, not both")
        image_regex = _compile(detect.get("image_regex"), "detect.image_regex")
        if VERSION_GROUP not in image_regex.groupindex:
            raise ComponentParamsError(
                f"detect.image_regex {image_regex.pattern!r} has no named group (?P<version>...)"
            )
        name_regex = (
            _compile(detect["name_regex"], "detect.name_regex")
            if detect.get("name_regex") is not None
            else None
        )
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
        return cls(
            component=str(params.get("component") or ""),
            kind=str(detect.get("kind") or ""),
            container=str(detect.get("container") or ""),
            image_regex=image_regex,
            supported=supported,
            namespace=str(detect["namespace"]) if detect.get("namespace") is not None else None,
            name=str(detect["name"]) if detect.get("name") is not None else None,
            name_regex=name_regex,
        )

    @property
    def container_field(self) -> str:
        return f"spec.template.spec.containers[{self.container}].image"

    def matches_workload(self, ref: ObjectRef) -> bool:
        if ref.group != WORKLOAD_GROUP or ref.kind != self.kind:
            return False
        if self.namespace is not None and ref.namespace != self.namespace:
            return False
        if self.name is not None and ref.name != self.name:
            return False
        return self.name_regex is None or self.name_regex.search(ref.name) is not None

    def images(self, obj: Mapping[str, Any]) -> list[Any]:
        """Images of the containers named `container` (normally at most one)."""
        spec: Any = obj
        for part in ("spec", "template", "spec"):
            spec = spec.get(part) if isinstance(spec, Mapping) else None
        containers = spec.get("containers") if isinstance(spec, Mapping) else None
        if not isinstance(containers, list):
            return []
        return [
            c.get("image") for c in containers if isinstance(c, Mapping) and c.get("name") == self.container
        ]

    def extract(self, image: Any) -> Extracted:
        if not isinstance(image, str) or not image:
            return Extracted(None, None, f"container {self.container} has no image")
        if is_digest_only(image):
            return Extracted(
                None, None, f"image {image!r} is pinned by digest only, so it has no version tag"
            )
        match = self.image_regex.search(image)
        text = match.group(VERSION_GROUP) if match is not None else None
        if text is None:
            return Extracted(
                None, None, f"image {image!r} does not match image_regex {self.image_regex.pattern!r}"
            )
        version = try_parse_version(text)
        if version is None:
            return Extracted(text, None, f"{text!r} read from image {image!r} is not a semantic version")
        return Extracted(text, version)
