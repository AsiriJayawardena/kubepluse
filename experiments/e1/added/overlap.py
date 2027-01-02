"""Compares the rule lists themselves, in both directions, without a cluster (PREREG E1, amendment of
2027-01-02).

    python -m experiments.e1.added.overlap --sources DIR      # tables into results/summary/e1-added/

DIR holds the unpacked source archives of the pinned tags as `kube-upgrade-check/` and `kubepreflight/`. Only
what can be matched by machine is compared: removed API versions, component flags, feature gates and volume
plugins, for changes that take effect in 1.25 to 1.37, the range that all three lists cover. What a rule says
is not compared.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import yaml

from experiments.common.gates import PREREG_REL, git
from experiments.common.manifest import sha256_file
from experiments.common.normalize import minor_tuple
from experiments.common.tables import Table
from experiments.e1.added.inputs import CONFIG, REPO, load_config
from experiments.e1.added.score import ADDED, OUT

FIRST, LAST = (1, 25), (1, 37)
Lists = dict[str, set[str]]
FAMILIES: Final = {
    "api": "API versions that are no longer served",
    "flag": "Component flags that are removed",
    "gate": "Feature gates that can no longer be set",
    "volume": "Volume plugins that are removed",
}


def in_range(version: Any) -> bool:
    minor = minor_tuple(str(version)) if version else None
    return minor is not None and FIRST <= minor <= LAST


def our_lists(kb: Path) -> Lists:
    found: Lists = {name: set() for name in FAMILIES}
    for path in sorted((kb / "k8s").glob("*/*.yaml")):
        entry = yaml.safe_load(path.read_text(encoding="utf-8"))
        kind, params = entry["check"]["kind"], entry["check"].get("params") or {}
        if not in_range(entry["applies"].get("version")) or "deprecat" in entry["change_type"]:
            continue
        if kind == "api_removed":
            group = f"{params['group']}/" if params.get("group") else ""
            found["api"].add(f"{group}{params['version']} {params['kind']}")
        elif kind == "flag_removed" and "feature-gates" in str(params.get("flag")):
            found["gate"].add(str(params.get("value_regex")))  # a pattern for the gates of one release
        elif kind == "flag_removed" and "flag_source" not in params:
            flags = params.get("flags") or [params["flag"]]
            found["flag"] |= {f"{params['component']} {flag}" for flag in flags}
        elif kind == "field_removed":
            path = str(params["path"])  # volumes[].cephfs in a pod, spec.cephfs in a PersistentVolume
            if path.startswith("volumes[].") or "PersistentVolume" in params["kinds"]:
                found["volume"].add(path.split(".")[1].lower())
    return found


def _rules(path: Path) -> list[dict[str, Any]]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    return doc if isinstance(doc, list) else next(v for v in doc.values() if isinstance(v, list))


def upgrade_check_lists(source: Path) -> Lists:
    found: Lists = {name: set() for name in FAMILIES}
    for r in _rules(source / "catalog/k8s-deprecations/removed-apis.json"):
        if in_range(r["removedIn"]):
            found["api"].add(f"{r['apiVersion']} {r['kind']}")
    for r in _rules(source / "catalog/k8s-config-breakers/config-breakers.json"):
        if not in_range(r["appliesFromVersion"]):
            continue
        if "eatureGate" in str(r["condition"]):
            found["gate"].add(str(r["value"]).partition("=")[0])
        elif r["source"] == "componentFlag":
            for component in str(r["component"]).split(","):
                found["flag"] |= {f"{component} {flag}" for flag in r["selectors"]}
    for r in _rules(source / "catalog/k8s-plugins/removed-volume-plugins.json"):
        if in_range(r.get("removedIn")):
            found["volume"].add(str(r["volumeSourceKey"]).lower())
    return found


def preflight_lists(source: Path) -> Lists:
    found: Lists = {name: set() for name in FAMILIES}
    for r in _rules(source / "internal/apicatalog/versioned_catalog.json"):
        if in_range(r.get("removedInVersion")):
            group = f"{r['group']}/" if r.get("group") else ""
            found["api"].add(f"{group}{r['version']} {r['kind']}")
    return found


def compared(ours: Lists, others: Mapping[str, Lists]) -> list[list[Any]]:
    rows = []
    for family, text in FAMILIES.items():
        for tool, theirs in others.items():
            a, b = ours[family], theirs[family]
            if family == "gate" and b:
                both = {g for g in b if any(re.search(pattern, f"{g}=true") for pattern in a)}
                rows.append([text, tool, f"{len(a)} patterns", len(b), len(both), "", len(b - both)])
            elif b:
                rows.append([text, tool, len(a), len(b), len(a & b), len(a - b), len(b - a)])
    return rows


def _listed(names: Iterable[str]) -> str:
    return ", ".join(sorted(names)) or "none"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E1, added comparison: the rule lists")
    parser.add_argument("--sources", type=Path, required=True)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    ours = our_lists(REPO / "kb")
    others = {
        "kube-upgrade-check": upgrade_check_lists(args.sources / "kube-upgrade-check"),
        "KubePreflight": preflight_lists(args.sources / "kubepreflight"),
    }
    note = (
        "Changes that take effect in 1.25 to 1.37. What a rule says and how well it detects is not compared."
    )
    tables = [
        Table(
            "e1-added-rules",
            "E1, added comparison: the rule lists, in both directions",
            [
                "What",
                "Compared with",
                "KubePulse",
                "The other",
                "In both",
                "Only KubePulse",
                "Only the other",
            ],
            compared(ours, others),
            notes=[ADDED, note],
            align="llrrrrr",
        ),
        Table(
            "e1-added-rules-missing",
            "E1, added comparison: what KubePulse's knowledge base does not have",
            ["What", "Found in", "Missing"],
            [
                [FAMILIES[f], tool, _listed(lists[f] - ours[f])]
                for tool, lists in others.items()
                for f in ("api", "flag", "volume")
                if lists[f]
            ],
            notes=[ADDED, "Feature gates are only counted."],
            align="lll",
        ),
    ]
    provenance = {
        "experiment": "E1, added comparison",
        "run_ids": [],
        "summary_git_sha": git(REPO, "rev-parse", "HEAD", check=False).stdout.strip() or None,
        "tools": load_config()["tools"],
        "config_sha256": sha256_file(CONFIG),
        "prereg_sha256": sha256_file(REPO / PREREG_REL),
        "generated_by": "python -m experiments.e1.added.overlap",
    }
    for table in tables:
        table.write(args.out, provenance)
    return 0


if __name__ == "__main__":
    sys.exit(main())
