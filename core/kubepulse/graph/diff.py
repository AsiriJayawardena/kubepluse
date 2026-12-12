"""Snapshot diff (`kubepulse diff A B`, docs/specs/data-formats.md §1 "Diff").

```json
{"from": "<id A>", "to": "<id B>",
 "added": ["apps/Deployment/shop/web"], "removed": ["..."],
 "changed": [{"key": "crd.projectcalico.org/BGPPeer//peer-with-route-reflectors",
              "patch": [{"op": "replace", "path": "/spec/peerSelector", "value": "..."}]}]}
```

Keys are `group/kind/namespace/name`. Patches are RFC 6902 operations (`add`, `remove`,
`replace`) with RFC 6901 paths, generated deterministically: maps are compared key by key (sorted),
lists that differ are replaced whole.

Fields that change on every collection without a configuration change are ignored:
`metadata.resourceVersion`, `metadata.managedFields` and `status`. `--include-status` keeps `status`.

This module only reads snapshots; it lives in `graph` for now because the slice-1 owner may not
edit `kubepulse/snapshot/` (move it to `kubepulse/snapshot/diff.py` with that package's owner).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from kubepulse.snapshot.model import Snapshot

IGNORED_METADATA: Final = ("resourceVersion", "managedFields")


def _escape(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def json_patch(old: Any, new: Any, path: str = "") -> list[dict[str, Any]]:
    """RFC 6902 operations that turn `old` into `new`."""
    if isinstance(old, Mapping) and isinstance(new, Mapping):
        ops: list[dict[str, Any]] = []
        for key in sorted(set(old) | set(new), key=str):
            child = f"{path}/{_escape(str(key))}"
            if key not in new:
                ops.append({"op": "remove", "path": child})
            elif key not in old:
                ops.append({"op": "add", "path": child, "value": new[key]})
            else:
                ops.extend(json_patch(old[key], new[key], child))
        return ops
    if old == new and type(old) is type(new):
        return []
    return [{"op": "replace", "path": path, "value": new}]


def _comparable(obj: Mapping[str, Any], include_status: bool) -> dict[str, Any]:
    out = dict(obj)
    if not include_status:
        out.pop("status", None)
    metadata = out.get("metadata")
    if isinstance(metadata, Mapping):
        out["metadata"] = {k: v for k, v in metadata.items() if k not in IGNORED_METADATA}
    return out


def diff_snapshots(a: Snapshot, b: Snapshot, *, include_status: bool = False) -> dict[str, Any]:
    keys_a, keys_b = set(a.by_key), set(b.by_key)
    changed = []
    for key in sorted(keys_a & keys_b):
        patch = json_patch(
            _comparable(a.by_key[key], include_status), _comparable(b.by_key[key], include_status)
        )
        if patch:
            changed.append({"key": key, "patch": patch})
    return {
        "from": a.id,
        "to": b.id,
        "added": sorted(keys_b - keys_a),
        "removed": sorted(keys_a - keys_b),
        "changed": changed,
    }
