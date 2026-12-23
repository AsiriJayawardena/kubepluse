"""Compaction: equal values of cache objects stored once (data-formats §1, "Large-cluster mode").

At 150,000 pods the cache's memory is mostly Python containers and strings that repeat from pod to
pod: the containers of one Deployment's pods, the default tolerations, resource maps, label keys
and values, image names. `Compactor.compact(obj)` returns an object **equal** to `obj` in which:

- strings of at most `MAX_POOLED_STRING` characters, and integers, come from a pool, so each
  distinct value is held once (values under `UNIQUE_KEYS`, and the object's own name, uid and
  timestamps, are left out: they rarely repeat and would only fill the pool);
- every dict and list subtree that holds no such unique value is looked up by its content (built
  bottom-up from its already-compacted children, so the lookup is one tuple per container) and,
  when an equal subtree is already pooled, that subtree is used instead.

The top-level object itself is never shared. Pools are bounded: when they hold `max_entries`
values together, they start afresh (objects keep what they share; new objects build new pools),
so values of deleted objects are not kept forever. Several informer threads may call `compact` at
once: a lost race only stores a duplicate.

Shared subtrees make one rule binding: **cache objects are read-only**. Every reader copies before
it changes anything (the journal's comparable forms, packs, snapshots through `reduce_object`);
`tests/service/test_service_compact.py` runs the main readers over compacted objects and checks
that nothing they were given changed.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

MAX_POOLED_STRING: Final = 256
DEFAULT_MAX_ENTRIES: Final = 250_000

# Keys whose values are (nearly) unique per object: their strings are not pooled, and a container
# holding one is never shared (it would only fill the pool).
UNIQUE_KEYS: Final = frozenset(
    {
        "time",
        "lastTransitionTime",
        "lastHeartbeatTime",
        "lastUpdateTime",
        "lastProbeTime",
        "lastScaleTime",
        "startedAt",
        "finishedAt",
        "startTime",
        "completionTime",
        "renewTime",
        "acquireTime",
        "containerID",
        "imageID",
        "podIP",
        "podIPs",
        "ip",
        "address",
        "bootID",
        "machineID",
        "systemUUID",
        "providerID",
        "podCIDR",
        "podCIDRs",
        "clusterIP",
        "clusterIPs",
    }
)
# Keys of the top-level `metadata` whose values belong to one object only.
METADATA_UNIQUE_KEYS: Final = frozenset(
    {"name", "generateName", "uid", "resourceVersion", "creationTimestamp", "deletionTimestamp", "selfLink"}
)

_DICT: Final = 0x44  # "D"
_LIST: Final = 0x4C  # "L"
_STR: Final = 0x73
_INT: Final = 0x69
_FLOAT: Final = 0x66
_BOOL: Final = 0x62
_NONE: Final = 0x6E
_CONTAINER: Final = 0x63


class Compactor:
    """Bounded pools of strings, integers and subtrees shared between cache objects."""

    def __init__(self, max_entries: int = DEFAULT_MAX_ENTRIES) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be at least 1")
        self.max_entries = max_entries
        self._values: dict[Any, Any] = {}  # str -> str, int -> int (never bool or float)
        self._trees: dict[tuple[Any, ...], Any] = {}
        self.resets = 0

    def __len__(self) -> int:
        return len(self._values) + len(self._trees)

    def _room(self) -> None:
        if len(self._values) + len(self._trees) >= self.max_entries:
            self._values = {}
            self._trees = {}
            self.resets += 1

    def _pooled(self, value: Any) -> Any:
        found = self._values.get(value)
        if found is not None:
            return found
        self._room()
        self._values[value] = value
        return value

    def compact(self, obj: Mapping[str, Any]) -> dict[str, Any]:
        """An object equal to `obj` that shares pooled values (module docstring). Never shared
        itself. A top-level object that is not a plain dict is copied as one."""
        out: dict[str, Any] = {}
        for key, child in obj.items():
            key = self._pooled(key) if type(key) is str else key
            if key == "metadata" and type(child) is dict:
                out[key] = self._metadata(child)
            else:
                out[key] = self._walk(child, key)[0]
        return out

    def _metadata(self, metadata: dict[str, Any]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, child in metadata.items():
            key = self._pooled(key) if type(key) is str else key
            if key in METADATA_UNIQUE_KEYS:
                out[key] = child  # one object's own value: never pooled
            else:
                out[key] = self._walk(child, key)[0]
        return out

    def _walk(self, value: Any, key: Any) -> tuple[Any, bool]:
        """(compacted value, whether it may be shared). `key` is the dict key the value sits
        under (a list passes its own key to its items)."""
        kind = type(value)
        if kind is str:
            if key in UNIQUE_KEYS:
                return value, False
            if len(value) <= MAX_POOLED_STRING:
                return self._pooled(value), True
            return value, True
        if kind is int:
            return self._pooled(value), True
        if kind is dict:
            return self._dict(value)
        if kind is list:
            return self._list(value, key)
        if kind is bool or kind is float or value is None:
            return value, True
        return value, False  # anything else (a datetime from YAML): kept as it is, never shared

    def _dict(self, value: dict[Any, Any]) -> tuple[Any, bool]:
        out: dict[Any, Any] = {}
        shareable = True
        kinds = bytearray((_DICT,))
        parts: list[Any] = []
        for key, child in value.items():
            if type(key) is str:
                key = self._pooled(key)
            else:
                shareable = False
            compacted, ok = self._walk(child, key)
            out[key] = compacted
            if not ok:
                shareable = False
            if shareable:
                parts.append(key)
                _tag(compacted, kinds, parts)
        if not shareable:
            return out, False
        return self._intern(bytes(kinds), parts, out), True

    def _list(self, value: list[Any], key: Any) -> tuple[Any, bool]:
        out: list[Any] = []
        shareable = True
        kinds = bytearray((_LIST,))
        parts: list[Any] = []
        for child in value:
            compacted, ok = self._walk(child, key)
            out.append(compacted)
            if not ok:
                shareable = False
            if shareable:
                _tag(compacted, kinds, parts)
        if not shareable:
            return out, False
        return self._intern(bytes(kinds), parts, out), True

    def _intern(self, kinds: bytes, parts: list[Any], built: Any) -> Any:
        """The pooled container equal to `built`, or `built` itself, now pooled. A key holds the ids
        of pooled child containers; the pooled parent keeps those children alive, so an id in a
        key always names the object it was taken from."""
        tree_key = (kinds, *parts)
        found = self._trees.get(tree_key)
        if found is not None:
            return found
        self._room()
        self._trees[tree_key] = built
        return built


def _tag(value: Any, kinds: bytearray, parts: list[Any]) -> None:
    """Append `value`'s type tag to `kinds` and its comparable form to `parts`: types are explicit,
    so `1`, `True`, `1.0` and `"1"` never match, and a container is matched by identity (its
    content is already pooled)."""
    kind = type(value)
    if kind is str:
        kinds.append(_STR)
        parts.append(value)
    elif kind is bool:
        kinds.append(_BOOL)
        parts.append(1 if value else 0)
    elif kind is int:
        kinds.append(_INT)
        parts.append(value)
    elif kind is float:
        kinds.append(_FLOAT)
        parts.append(value.hex())  # -0.0 and 0.0 differ in JSON
    elif value is None:
        kinds.append(_NONE)
        parts.append(None)
    else:
        kinds.append(_CONTAINER)
        parts.append(id(value))
