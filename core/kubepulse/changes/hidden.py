"""Values the change journal must never keep, and keyed digests that tell it *that* they changed.

The cache holds reduced objects (data-formats §1): env literals are `"<redacted>"` and ConfigMaps
outside the allowlist keep key names only. Comparing two reduced objects therefore cannot see an
env value or a ConfigMap value change. So the cache computes, at ingest and from the raw object, a
keyed digest of every value the reduction hides (`hidden_digests`) and keeps it next to the reduced
object. The journal compares digests, never values.

- The digest key is random per process (`secrets.token_bytes`) and never stored, logged or sent;
  digests themselves are never stored either. They only live in memory beside the cached object,
  and only equality between two digests of the same process is ever used.
- A digest is BLAKE2b keyed with that key (a MAC), so even a leaked digest cannot be checked
  against guessed values.

`Hidden` is the stand-in for a hidden value inside the journal's comparable forms (`diff.py`). It
compares by digest and is rendered as `"<redacted>"` or as a `value_changed` op, never as a value.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Mapping
from typing import Any, Final, Literal

from kubepulse.snapshot.formats import api_group, canonical_json, configmap_data_allowed

_KEY: Final = secrets.token_bytes(32)
DIGEST_SIZE: Final = 12

HiddenKind = Literal["env", "configmap", "annotation", "arg"]


def keyed_digest(value: Any) -> str:
    """A per-process MAC of a value. Equal values give equal digests within one process only."""
    data = value if isinstance(value, str) else canonical_json(value)
    return hashlib.blake2b(
        data.encode("utf-8", "surrogatepass"), key=_KEY, digest_size=DIGEST_SIZE
    ).hexdigest()


class Hidden:
    """A value the journal may not keep. Equal when the digests match or either digest is unknown.

    An unknown digest (None) happens when the raw value was never seen (an object reduced before it
    reached the cache). Treating it as equal avoids reporting a change that cannot be told apart;
    key additions and removals are still seen structurally.
    """

    __slots__ = ("digest", "key", "kind")
    __hash__ = None  # type: ignore[assignment]

    def __init__(self, digest: str | None, key: str, kind: HiddenKind) -> None:
        self.digest = digest
        self.key = key
        self.kind = kind

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Hidden):
            return NotImplemented
        return self.digest is None or other.digest is None or self.digest == other.digest

    def __repr__(self) -> str:  # never shows the digest
        return f"Hidden({self.kind}:{self.key})"


def escape_token(token: str | int) -> str:
    return str(token).replace("~", "~0").replace("/", "~1")


def pointer(tokens: list[str | int] | tuple[str | int, ...]) -> str:
    """RFC 6901 JSON pointer of a token path (`""` for the whole document)."""
    return "".join("/" + escape_token(t) for t in tokens)


def _env_digests(value: Any, path: list[str | int], out: dict[str, str]) -> None:
    """Mirror of `snapshot.reduce.redact_env`: every literal `value` of any `env` list entry."""
    if isinstance(value, Mapping):
        for key, child in value.items():
            if key == "env" and isinstance(child, list):
                for index, entry in enumerate(child):
                    if isinstance(entry, Mapping) and "value" in entry:
                        out[pointer([*path, "env", index, "value"])] = keyed_digest(entry["value"])
            _env_digests(child, [*path, str(key)], out)
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _env_digests(child, [*path, index], out)


def hidden_digests(raw: Mapping[str, Any]) -> dict[str, str]:
    """JSON pointer -> keyed digest of each value that `reduce_object` hides in this raw object.

    Covers env literals (anywhere in the object) and the `data`/`binaryData` values of ConfigMaps
    outside the allowlist. Pointers are valid in the reduced object as well: reduction keeps the
    structure around these values.
    """
    out: dict[str, str] = {}
    kind = raw.get("kind")
    api_version = raw.get("apiVersion")
    metadata = raw.get("metadata")
    if (
        kind == "ConfigMap"
        and isinstance(api_version, str)
        and api_group(api_version) == ""
        and isinstance(metadata, Mapping)
    ):
        namespace = metadata.get("namespace")
        name = metadata.get("name")
        if not configmap_data_allowed(
            namespace if isinstance(namespace, str) else "", name if isinstance(name, str) else ""
        ):
            for data_field in ("data", "binaryData"):
                data = raw.get(data_field)
                if isinstance(data, Mapping):
                    for key, value in data.items():
                        out[pointer([data_field, str(key)])] = keyed_digest(value)
    _env_digests(raw, [], out)
    return out
