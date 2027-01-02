"""Scores the added comparison, by the rules of config.yaml (PREREG E1, amendment of 2027-01-02).

    python -m experiments.e1.added.score results/e1/added/<run-id>    # into results/summary/e1-added/

Per planted object and tool: `found` (a finding names the object, under a rule that can mean this problem),
`object only` (the object is named, for another reason), `rule only` (the rule fires, without this object),
`missed`, `refused` (the tool does not accept the target version) or `failed` (no readable output). On an
object without the risk, `found` is a false alarm. Everything else that a tool reports is counted, not judged.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from experiments.common.gates import PREREG_REL, git
from experiments.common.manifest import sha256_file
from experiments.common.normalize import KBInfo, from_kubepulse, kb_categories
from experiments.common.tables import Table
from experiments.e1.added.inputs import (
    CONFIG,
    REPO,
    TOOLS,
    Input,
    Planted,
    accepts,
    load_config,
    load_inputs,
    same_name,
)

OUT: Final = REPO / "results" / "summary" / "e1-added"
LABEL: Final = {
    "kubepulse": "KubePulse",
    "kube-upgrade-check": "kube-upgrade-check",
    "kubepreflight": "KubePreflight",
}
ADDED: Final = "Added after the results of E1 were known (amendment of 2027-01-02). It decides no hypothesis."


def names_object(finding: Mapping[str, Any], tool: str, unit: Planted) -> bool:
    if tool == "kube-upgrade-check":
        texts = [finding.get("resourceName") or "", *(finding.get("affectedResources") or ())]
        texts += finding.get("evidence") or ()
        wanted = f"{unit.namespace}/{unit.name}" if unit.namespace else unit.name
        return any(same_name(wanted, str(t)) for t in texts)
    return any(
        r.get("kind") == unit.kind
        and (r.get("namespace") or "") == unit.namespace
        and same_name(unit.name, str(r.get("name") or ""))
        for r in finding.get("resources") or ()
    )


def outcome(doc: Any, tool: str, unit: Planted, accepted: Mapping[str, Any], kb: Mapping[str, KBInfo]) -> str:
    if not isinstance(doc, Mapping) or not isinstance(doc.get("findings"), list):
        return "failed"
    if tool == "kubepulse":
        units, _ = from_kubepulse(doc, input_id="", view="", target="", kb=kb)
        named = [u for u in units if (u.kind, u.namespace) == (unit.kind, unit.namespace)]
        named = [u for u in named if same_name(unit.name, u.name)]
        fitting = [u.category for u in units if u.category == unit.category]
        right = any(u.category == unit.category for u in named)
    else:
        rules = accepted[unit.category][tool]
        named = [f for f in doc["findings"] if names_object(f, tool, unit)]
        fitting = [f["ruleId"] for f in doc["findings"] if accepts(rules, str(f.get("ruleId")))]
        right = any(accepts(rules, str(f.get("ruleId"))) for f in named)
    return "found" if right else "object only" if named else "rule only" if fitting else "missed"


def because(doc: Any, tool: str, unit: Planted, accepted: Mapping[str, Any]) -> str:
    """The rules on which a find rests. The accepted rules are wide, so a reader has to see them."""
    if tool == "kubepulse" or not isinstance(doc, Mapping):
        return ""
    fitting = {
        str(f["ruleId"])
        for f in doc.get("findings") or ()
        if accepts(accepted[unit.category][tool], str(f.get("ruleId"))) and names_object(f, tool, unit)
    }
    return ", ".join(sorted(r.removeprefix("rtz-k8s-") for r in fitting))


def read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def severities(doc: Any) -> str:
    found = doc.get("findings") if isinstance(doc, Mapping) else None
    counts = Counter(str(f.get("severity")).lower() for f in found or ())
    return ", ".join(f"{n} {s}" for s, n in sorted(counts.items())) or "none"


def analyze(run_dir: Path, config: Mapping[str, Any], inputs: Sequence[Input]) -> dict[str, Any]:
    kb, accepted = kb_categories(REPO / "kb"), config["accepted"]
    planted, absent, others, unstable = [], [], [], []
    for item in inputs:
        if not (run_dir / item.id / "done.json").is_file():
            raise FileNotFoundError(f"{item.id} is not scanned yet")
        for moment in item.moments:
            folder = run_dir / item.id / moment
            exits = {r["name"]: r["exit"] for r in read(folder / "runs.json") or ()}

            def judge(tool: str, unit: Planted, folder: Path = folder, exits: dict[str, int] = exits) -> str:
                file, lowest = folder / f"{tool}-1.json", folder / f"{tool}-lowest-1.json"
                said = (folder / f"{tool}-1.err").read_text(encoding="utf-8") if exits[f"{tool}-1"] else ""
                if not file.is_file() and "is not supported by this KubePreflight build" in said:
                    extra = outcome(read(lowest), tool, unit, accepted, kb)
                    rules = because(read(lowest), tool, unit, accepted)
                    return f"refused (with its lowest target: {extra}{': ' + rules if rules else ''})"
                result, rules = outcome(read(file), tool, unit, accepted, kb), ""
                if result == "found":
                    rules = because(read(file), tool, unit, accepted)
                return f"{result}: {rules}" if rules else result

            real = moment == "before"
            for unit in item.planted if real else ():
                planted.append((item, unit, {t: judge(t, unit) for t in TOOLS}))
            for unit in item.absent if real else item.planted:
                absent.append((item, unit, {t: judge(t, unit) for t in TOOLS}))
            docs = {t: [read(folder / f"{t}-{n}.json") for n in (1, 2)] for t in TOOLS}
            others.append((item, moment, {t: severities(d[0]) for t, d in docs.items()}))
            keys = {"kubepulse": "kb_id"}
            for tool, (one, two) in docs.items():
                seen = [
                    sorted(str(f.get(keys.get(tool, "ruleId"))) for f in (d or {}).get("findings") or ())
                    for d in (one, two)
                ]
                if seen[0] != seen[1]:
                    unstable.append((item.id, moment, tool))
    return {"planted": planted, "absent": absent, "others": others, "unstable": unstable}


def build(m: Mapping[str, Any]) -> list[Table]:
    head = [LABEL[t] for t in TOOLS]

    def row(item: Input, unit: Planted, said: Mapping[str, str]) -> list[Any]:
        name = f"{unit.kind} {unit.namespace + '/' if unit.namespace else ''}{unit.name}"
        return [item.id, unit.category, name, item.target, *(said[t] for t in TOOLS)]

    groups: dict[tuple[str, str], list[Mapping[str, str]]] = {}
    for item, unit, said in m["planted"]:
        source = "E3's upgrade problems" if item.id.startswith("c") else "E1's scenarios"
        groups.setdefault((source, unit.category), []).append(said)
    unstable = ", ".join(f"{i} {w} {t}" for i, w, t in m["unstable"]) or "none"
    return [
        Table(
            "e1-added-summary",
            "E1, added comparison: planted risks found",
            ["Where from", "Category", "Planted", *head],
            [
                [source, category, len(rows), *(sum(r[t].startswith("found") for r in rows) for t in TOOLS)]
                for (source, category), rows in groups.items()
            ],
            notes=[
                ADDED,
                "E3's problems were written so that KubePulse reports each of them: they show what the "
                "others find of KubePulse's findings, never the reverse.",
                "KubePreflight refuses targets below 1.25. They count as not found; see e1-added-objects.",
                "KubePreflight's finds for webhooks rest on WH-004 alone: a certificate that expires soon, "
                "which is a trait of our test clusters, and not the fragile backend.",
            ],
            align="llrrrr",
        ),
        Table(
            "e1-added-objects",
            "E1, added comparison: every planted object",
            ["Input", "Category", "Object", "Target", *head],
            [row(*x) for x in m["planted"]],
            notes=[ADDED, "After 'found': the rules that name the object."],
            align="lllllll",
        ),
        Table(
            "e1-added-clean",
            "E1, added comparison: objects without the risk ('found' is a false alarm)",
            ["Input", "Category", "Object", "Target", *head],
            [row(*x) for x in m["absent"]],
            notes=[ADDED],
            align="lllllll",
        ),
        Table(
            "e1-added-others",
            "E1, added comparison: all findings per cluster, not judged",
            ["Input", "Moment", *head],
            [[i.id, moment, *(said[t] for t in TOOLS)] for i, moment, said in m["others"]],
            notes=[
                ADDED,
                f"Two scans of one cluster gave different rules: {unstable}.",
                "The reason: KubePreflight reads objects through old API versions, and kube-upgrade-check "
                "then reports that somebody still asks for them. Only the first scans are scored. They come "
                "before KubePreflight, but after our own snapshot, which causes one such finding up to 1.24. "
                "So the numbers of kube-upgrade-check for the moment 'control' are too high.",
            ],
            align="lllll",
        ),
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E1, added comparison: the tables")
    parser.add_argument("run", type=Path)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    if args.run.name.startswith("dev-") and args.out == OUT:
        sys.stderr.write("score: a dev run never goes into results/summary: give --out\n")
        return 2
    config = load_config()
    m = analyze(args.run, config, list(load_inputs(config)))
    provenance = {
        "experiment": "E1, added comparison",
        "run_ids": [args.run.name],
        "git_sha": (read(args.run / "manifest.json") or {}).get("git_sha"),
        "summary_git_sha": git(REPO, "rev-parse", "HEAD", check=False).stdout.strip() or None,
        "tools": config["tools"],
        "config_sha256": sha256_file(CONFIG),
        "prereg_sha256": sha256_file(REPO / PREREG_REL),
        "generated_by": "python -m experiments.e1.added.score",
    }
    for table in build(m):
        table.write(args.out, provenance)
    return 0


if __name__ == "__main__":
    sys.exit(main())
