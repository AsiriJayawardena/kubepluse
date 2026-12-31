"""The fields the Kubernetes API defines for its built-in kinds (data-formats §6).

- **Evidence step** (`api_fields`): a patch may use a field name that no evidence item shows when the
  API defines that field at exactly that path. `maxUnavailable` under a budget's `spec` is not an
  invention, although the budget at hand uses `minAvailable`. Map keys (labels, annotations, `data`,
  resource names) are never such fields.
- **Effect step** (`type_problem`): a value of the wrong type (`replicas: "two"`, a number as an env
  value) is refused by the API server, so such a patch does not apply. And `never_served`: a `vN`
  version of a kind that the API does not define.

The definitions come from the typed models of the `kubernetes` Python client, which core already
ships: each model class maps its attributes to JSON names (`attribute_map`) and to types
(`openapi_types`). Only those tables are read. This is the one module of the remediation package that
imports the client's package, and only its model types: no API client, no configuration, no request
(`tests/remediation/test_remediation_safety.py`). The import takes about a second, so it happens on
first use, inside the validation thread.

A custom resource, or an API version the client has no model for (`policy/v1beta1`), has no type
here, and then nothing is known: the evidence rule applies unchanged.
"""

from __future__ import annotations

import functools
import re
from collections.abc import Mapping
from importlib.metadata import version as installed_version
from typing import Any, Final

from kubepulse.remediation.gitops.jsonpatch import PatchError, format_pointer, parse_pointer
from kubepulse.remediation.patched import is_built_in

# The client writes `List[V1Container]` and `Dict[str, str]`; other generator versions write
# `list[V1Container]` and `dict(str, str)`.
_LIST: Final = re.compile(r"^[Ll]ist\[(?P<item>.+)\]$")
_MAP: Final = re.compile(r"^[Dd]ict[\[(]\s*str\s*,\s*(?P<value>.+)[\])]$")
_INDEX: Final = re.compile(r"^(?:\d+|-)$")
_VERSION: Final = re.compile(r"^v\d+(?:(?:alpha|beta)\d+)?$")
_STABLE: Final = re.compile(r"^v\d+$")
# Every form a version of a built-in kind has had: enough to tell that the client knows the kind.
_KNOWN_VERSIONS: Final = tuple(
    f"v{major}{stage}" for major in (1, 2) for stage in ("", "alpha1", "alpha2", "alpha3", "beta1", "beta2")
)
# Quantities have the type `str` in the client, but the API takes a plain number for them too.
QUANTITY_FIELDS: Final = frozenset(
    {
        "allocatable",
        "averageValue",
        "capacity",
        "default",
        "defaultRequest",
        "divisor",
        "hard",
        "limits",
        "max",
        "maxLimitRequestRatio",
        "min",
        "overhead",
        "requests",
        "sizeLimit",
        "used",
    }
)
_QUANTITY_TYPES: Final = frozenset({"V2MetricTarget", "V2MetricValueStatus"})


@functools.cache
def _fields(name: str) -> Mapping[str, str] | None:
    """JSON field name -> type of one model class, or None when the client has no such model."""
    from kubernetes.client import models

    model = getattr(models, name, None) if name.isidentifier() else None
    names, types = getattr(model, "attribute_map", None), getattr(model, "openapi_types", None)
    if not isinstance(names, Mapping) or not isinstance(types, Mapping):
        return None
    return {str(json_name): str(types.get(attribute, "object")) for attribute, json_name in names.items()}


def kind_type(api_version: str, kind: str) -> str | None:
    """The type of a built-in kind (`policy/v1`, `PodDisruptionBudget`: `V1PodDisruptionBudget`), or None."""
    version = api_version.rpartition("/")[2]
    if not is_built_in(api_version) or not _VERSION.match(version) or not kind:
        return None
    name = version.capitalize() + kind
    return name if _fields(name) is not None else None


def never_served(group: str, kind: str, version: str, release: str) -> bool:
    """Whether no Kubernetes release up to `release` ("1.25") served the stable version `vN` of a kind.

    A stable version that was served once stays, so the client's models, one per version and kind, hold
    every one up to the client's own release (`kubernetes` 37 is Kubernetes 1.37). False whenever that
    cannot be told: an alpha or beta version, a later release, or a kind the client has no model of.
    """
    major, _, minor = release.partition(".")
    if major != "1" or not minor.isdigit() or int(minor) > int(installed_version("kubernetes").split(".")[0]):
        return False
    if not _STABLE.match(version):
        return False
    # A name that two groups use carries its group: `EventsV1Event`, `ResourceV1ResourceClaim`.
    prefixes = ("", "Core", group.partition(".")[0].capitalize())

    def modelled(one: str) -> bool:
        return any(_fields(f"{prefix}{one.capitalize()}{kind}") is not None for prefix in prefixes)

    return not modelled(version) and any(modelled(one) for one in _KNOWN_VERSIONS)


def field_type(parent: str | None, name: str) -> str | None:
    """The type of the field `name` of a model type, or None when the API defines no such field there."""
    fields = _fields(parent) if parent is not None else None
    return None if fields is None else fields.get(name)


def item_type(parent: str | None) -> str | None:
    """The type of a list type's entries, or None when `parent` is not a list."""
    match = _LIST.match(parent or "")
    return match.group("item") if match else None


def value_type(parent: str | None) -> str | None:
    """The type of a map type's values, or None when `parent` is not a map."""
    match = _MAP.match(parent or "")
    return match.group("value") if match else None


class _Fields:
    """The field names of a patch, each known or not at every place it is used."""

    def __init__(self) -> None:
        self.known: set[str] = set()
        self.unknown: set[str] = set()

    def step(self, parent: str | None, name: str) -> str | None:
        """The type below `name`; records whether the API defines `name` as a field of `parent`."""
        found = field_type(parent, name)
        (self.known if found is not None else self.unknown).add(name)
        return found if found is not None else value_type(parent)

    def pointer(self, root: str | None, pointer: Any) -> str | None:
        """Walk a JSON pointer from `root`; the type it ends at."""
        try:
            segments = parse_pointer(pointer) if isinstance(pointer, str) else []
        except PatchError:
            return None
        current = root
        for segment in segments:
            current = item_type(current) if _INDEX.match(segment) else self.step(current, segment)
        return current

    def walk(self, value: Any, current: str | None) -> None:
        if isinstance(value, Mapping):
            for name, child in value.items():
                if not str(name).startswith("$"):
                    self.walk(child, self.step(current, str(name)))
        elif isinstance(value, list):
            entry = item_type(current)
            for child in value:
                self.walk(child, entry)


def api_fields(patch: Mapping[str, Any]) -> frozenset[str]:
    """The field names of a patch that the Kubernetes API defines at every path the patch uses them.

    A name that is right in one place and wrong in another is not in the result, and neither is
    anything below a value of the wrong shape (a map where the API has a list).
    """
    target = patch.get("target") or {}
    root = kind_type(str(target.get("apiVersion") or ""), str(target.get("kind") or ""))
    if root is None:
        return frozenset()
    fields = _Fields()
    body = patch.get("body")
    if patch.get("format") == "json-patch":
        for op in body if isinstance(body, list) else ():
            if not isinstance(op, Mapping):
                continue
            fields.pointer(root, op.get("from"))
            fields.walk(op.get("value"), fields.pointer(root, op.get("path")))
    else:
        fields.walk(body, root)
    return frozenset(fields.known - fields.unknown)


def type_problem(api_version: str, kind: str, obj: Mapping[str, Any]) -> str | None:
    """Where an object of a built-in kind does not have the type the API defines, such as
    "/spec/replicas is not a number"; None when every value fits, or when there is no model.

    Fields the model does not know are not judged: the API server drops them.
    """

    def visit(value: Any, expected: str | None, path: tuple[str, ...], number_ok: bool) -> str | None:
        if value is None or expected is None or expected in ("object", "datetime", "date"):
            return None
        where = format_pointer(path) or "/"
        if (entry := item_type(expected)) is not None:
            if not isinstance(value, list):
                return f"{where} is not a list"
            entries = enumerate(value)
            return next((p for i, v in entries if (p := visit(v, entry, (*path, str(i)), number_ok))), None)
        if (member := value_type(expected)) is not None:
            if not isinstance(value, Mapping):
                return f"{where} is not a map"
            pairs = ((str(k), v) for k, v in value.items())
            return next((p for k, v in pairs if (p := visit(v, member, (*path, k), number_ok))), None)
        number = isinstance(value, int | float) and not isinstance(value, bool)
        if expected in ("str", "bytes"):
            return None if isinstance(value, str) or (number and number_ok) else f"{where} is not a text"
        if expected in ("int", "float"):
            whole = expected == "float" or (number and value % 1 == 0 and abs(value) < 2**63)
            return None if number and whole else f"{where} is not a {'whole ' if number else ''}number"
        if expected == "bool":
            return None if isinstance(value, bool) else f"{where} is not true or false"
        if (fields := _fields(expected)) is None:
            return None
        if not isinstance(value, Mapping):
            return f"{where} is not an object"
        for name, child in value.items():
            quantity = name in QUANTITY_FIELDS or expected in _QUANTITY_TYPES
            if problem := visit(child, fields.get(str(name)), (*path, str(name)), quantity):
                return problem
        return None

    return visit(obj, kind_type(api_version, kind), (), False)
