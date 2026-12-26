"""Run the held-out incident study (PREREG E1.10) on the frozen KubePulse and the three baselines.

KubePulse's code and KB must be the ones E1 used (tag `kb-v1`), so the study needs a separate checkout of
that commit, and this module runs in that checkout's environment:

    git worktree add --detach DIR 04e065d && (cd DIR/core && uv sync --frozen)
    VIRTUAL_ENV= uv run --project DIR/core python -m experiments.e1.run_incidents --frozen DIR

The rules are in `experiments/e1/incidents/README.md`. A finding is a candidate when it names one of the
incident's trigger objects, under the trigger's category when one is given. Without a candidate the incident
gets the label its `incident.yaml` declared beforehand. With one, a person must read it against
`counts_as_detected`, and the label is `review` until `--reviewed ID=detected|missed` records the reading.

No step contacts a cluster (`baselines.offline_env`).
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yaml

from experiments.common.gates import git
from experiments.common.manifest import build_manifest, sha256_file, write_json, write_jsonl
from experiments.common.normalize import (
    BASELINES,
    Unit,
    Unmapped,
    baseline_units,
    from_kubepulse,
    kb_categories,
    merge_units,
    norm_ns,
)
from experiments.common.tables import Table
from experiments.e1 import baselines as bl
from experiments.e1 import views
from experiments.e1.determinism import findings_hash
from experiments.e1.run import REPO, load_config, new_run_id, resolve_tools

INCIDENTS = REPO / "experiments" / "e1" / "incidents"
CONFIG = REPO / "experiments" / "e1" / "config.yaml"
# The commit that added the snapshots, before any tool ran on them.
SNAPSHOT_COMMIT = "69212a0"
FROZEN_COMMIT = "04e065d"
COLLECTED_AT = "2026-12-26T00:00:00Z"
# Shared code that must be what E1 ran.
FROZEN_FILES = (
    "experiments/PREREG.md",
    "experiments/e1/config.yaml",
    "experiments/e1/baselines",
    "experiments/e1/baselines.py",
    "experiments/e1/views.py",
    "experiments/e1/determinism.py",
    "experiments/common/normalize.py",
)


def trigger_keys(objects: Sequence[str]) -> set[tuple[str, str, str]]:
    """`group/Kind/namespace/name` to (kind, namespace, name): an E1 unit ignores the API group (E1.2)."""
    keys = set()
    for text in objects:
        _group, kind, namespace, name = text.split("/", 3)
        keys.add((kind, norm_ns(namespace), name))
    return keys


def candidates(units: Sequence[Unit], incident: dict[str, Any]) -> tuple[list[Unit], list[Unit]]:
    """(units on a trigger object under its category, every unit on a trigger object)."""
    keys = trigger_keys(incident["trigger"]["objects"])
    category = incident["trigger"]["category"]
    on_trigger = [u for u in units if (u.kind, u.namespace, u.name) in keys]
    return [u for u in on_trigger if category is None or u.category == category], on_trigger


def label_of(incident: dict[str, Any], found: Sequence[Unit], reviewed: str | None) -> str:
    if not found:
        return str(incident["if_not_detected"]["label"])
    if reviewed == "detected":
        return "detected"
    if reviewed == "missed":
        return str(incident["if_not_detected"]["label"])
    return "review"


def check_frozen(frozen: Path, tag: str) -> list[str]:
    """Reasons the study may not run; empty when the code, KB and incident files are the committed ones."""
    import kubepulse

    problems = []
    module = Path(kubepulse.__file__).resolve()
    if not module.is_relative_to(frozen):
        problems.append(f"kubepulse is imported from {module}, not from {frozen}")
    want = git(REPO, "rev-parse", f"{FROZEN_COMMIT}^{{commit}}").stdout.strip()
    if git(frozen, "rev-parse", "HEAD").stdout.strip() != want:
        problems.append(f"the frozen checkout is not at {FROZEN_COMMIT}")
    if git(frozen, "status", "--porcelain").stdout.strip():
        problems.append("the frozen checkout has changes")
    if git(frozen, "diff", "--quiet", tag, "--", "kb/", check=False).returncode != 0:
        problems.append(f"the frozen checkout's kb/ differs from {tag}")
    if git(REPO, "diff", "--quiet", FROZEN_COMMIT, "--", *FROZEN_FILES, check=False).returncode != 0:
        problems.append(f"shared experiment code differs from {FROZEN_COMMIT}")
    paths = [p.relative_to(REPO).as_posix() for p in sorted(INCIDENTS.iterdir()) if p.is_dir()]
    if git(REPO, "diff", "--quiet", SNAPSHOT_COMMIT, "--", *paths, check=False).returncode != 0:
        problems.append(f"the incident files differ from {SNAPSHOT_COMMIT}")
    if git(REPO, "ls-files", "--others", "--", *paths).stdout.strip():
        problems.append("the incident directories hold untracked files")
    return problems


def write_directory_snapshot(src: Path, out: Path) -> None:
    from kubepulse.snapshot.writer import write_snapshot

    meta = yaml.safe_load((src / "meta.yaml").read_text(encoding="utf-8"))
    objects = list(yaml.safe_load_all((src / "objects.yaml").read_text(encoding="utf-8")))
    if len(objects) == 1 and isinstance(objects[0], list):
        objects = objects[0]
    write_snapshot(
        out,
        [o for o in objects if o],
        source="fixture",
        collected_at=COLLECTED_AT,
        server_version=meta.get("server_version"),
        node_versions=meta.get("node_versions"),
    )


def run_incident(
    src: Path, run_dir: Path, frozen: Path, cfg: dict[str, Any], tools: Any, kb: Any, uv: str
) -> dict[str, Any]:
    incident = yaml.safe_load((src / "incident.yaml").read_text(encoding="utf-8"))
    iid = incident["id"]
    current, target = str(incident["run"]["current"]), str(incident["run"]["target"])
    work = run_dir / "inputs" / iid
    snapshot = work / "snapshot"
    write_directory_snapshot(src, snapshot)
    kubeconfig = run_dir / "empty.kubeconfig"
    timeout = float(cfg["baselines"]["timeout_s"])
    units: list[Unit] = []
    unmapped: list[Unmapped] = []
    runs: list[bl.ToolRun] = []
    docs: list[dict[str, Any]] = []

    for rep, seed in enumerate(cfg["kubepulse"]["hash_seeds"], start=1):
        out = work / f"kubepulse.{rep}.json"
        argv = bl.kubepulse_snapshot_cmd(uv, snapshot.resolve(), target, readiness=True, out=out.resolve())
        argv += ["--current", current]
        env = bl.kubepulse_env(
            kubeconfig, source_date_epoch=int(cfg["kubepulse"]["source_date_epoch"]), hash_seed=int(seed)
        )
        run = bl.run_tool(
            "kubepulse",
            "snapshot",
            argv,
            cwd=frozen / "core",
            env=env,
            out_dir=work,
            timeout_s=timeout,
            stem=f"kubepulse.{rep}",
        )
        if run.status == "ok" and run.exit_code in (0, 3) and out.is_file():
            docs.append(json.loads(out.read_text(encoding="utf-8")))
        elif run.status == "ok":
            run.status = "failed"
            run.note = (work / run.stderr_file).read_text(encoding="utf-8", errors="replace")[-500:]
        runs.append(run)
    if docs:
        u, m = from_kubepulse(docs[0], input_id=iid, view="snapshot", target=target, kb=kb)
        units += u
        unmapped += m

    env = bl.offline_env(kubeconfig)
    database = (REPO / cfg["baselines"]["kubepug"]["database"]).resolve()
    infos = views.materialize_snapshot(snapshot, work / "views")
    for tool in BASELINES:
        for info in infos:
            view_dir = work / "views" / info.directory
            if not info.files:
                runs.append(bl.skipped(tool, info.view, "empty view: no objects to scan"))
                continue
            binary = tools[tool].path
            argv = {
                "pluto": lambda b=binary: bl.pluto_cmd(b, target),
                "kubent": lambda b=binary, f=info.files: bl.kubent_cmd(b, f, target),
                "kubepug": lambda b=binary: bl.kubepug_cmd(b, ".", target, database),
            }[tool]()
            run = bl.run_tool(
                tool, info.view, argv, cwd=view_dir, env=env, out_dir=work / "out", timeout_s=timeout
            )
            runs.append(run)
            if run.status == "ok":
                text = (work / "out" / run.stdout_file).read_text(encoding="utf-8", errors="replace")
                u, m = baseline_units(tool, text, input_id=iid, view=info.view, target=target)
                units += u
                unmapped += m
    return {
        "incident": incident,
        "directory": src.name,
        "views": [v.to_dict() for v in infos],
        "deterministic": len(docs) == 2 and findings_hash(docs[0]) == findings_hash(docs[1]),
        "coverage": (docs[0].get("coverage") if docs else None),
        "kb_version": (docs[0].get("kb_version") if docs else None),
        "errors": (docs[0].get("errors") if docs else None),
        "units": merge_units(units),
        "unmapped": unmapped,
        "runs": runs,
    }


def outcome_row(result: dict[str, Any], reviewed: str | None) -> dict[str, Any]:
    incident = result["incident"]
    row: dict[str, Any] = {
        "id": incident["id"],
        "title": incident["title"],
        "date": incident["date"],
        "trigger_type": incident["trigger"]["type"],
        "change": incident["trigger"]["change"],
        "current": str(incident["run"]["current"]),
        "target": str(incident["run"]["target"]),
        "category": incident["trigger"]["category"],
        "counts_as_detected": incident["trigger"]["counts_as_detected"],
        "status": "failed" if any(r.status == "failed" for r in result["runs"]) else "ok",
        "deterministic": result["deterministic"],
        "tools": {},
    }
    for tool in ("kubepulse", *BASELINES):
        units = [u for u in result["units"] if u.tool == tool]
        found, on_trigger = candidates(units, incident)
        row["tools"][tool] = {
            "units": len(units),
            "on_trigger": [_unit(u) for u in on_trigger],
            "candidates": [_unit(u) for u in found],
        }
    found, _ = candidates([u for u in result["units"] if u.tool == "kubepulse"], incident)
    row["label"] = label_of(incident, found, reviewed)
    row["reviewed"] = reviewed
    miss = incident["if_not_detected"]
    row["check_kind"] = miss["check_kind"] if row["label"] == "kb_gap" else None
    row["reason"] = None if row["label"] in ("detected", "review") else miss["reason"]
    return row


def _unit(u: Unit) -> dict[str, Any]:
    return {
        "category": u.category,
        "object": f"{u.kind}/{u.namespace}/{u.name}",
        "kb_ids": u.kb_ids,
        "severity": u.severity,
        "api_version": u.api_version,
    }


def write_tables(rows: Sequence[dict[str, Any]], out: Path, provenance: dict[str, Any]) -> None:
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["label"]] = counts.get(r["label"], 0) + 1
    columns = ["Incident", "Upgrade", "Trigger category", "Label", "Check kind needed", "KubePulse"]
    columns += ["Pluto", "kubent", "kubepug"]
    body = []
    for r in rows:
        same = r["current"] == r["target"]
        cells = [
            f"{r['id']} {r['title']}",
            f"add-on on {r['target']}" if same else f"{r['current']} to {r['target']}",
            r["category"] or "none fits",
            r["label"],
            r["check_kind"] or "-",
        ]
        for tool in ("kubepulse", *BASELINES):
            t = r["tools"][tool]
            cells.append(f"{len(t['candidates'])} on trigger, {t['units']} in all")
        body.append(cells)
    notes = [
        "Labels: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) + ".",
        "Tool cells: findings on a trigger object under the trigger's category, and all findings.",
        "Rules fixed before the run: experiments/e1/incidents/README.md. Never pooled with Tier 1.",
    ]
    table = Table(
        name="e1-incidents",
        title="E1: held-out incident study, one row per public outage",
        columns=columns,
        rows=body,
        notes=notes,
    )
    table.write(out, provenance)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--frozen", type=Path, required=True, help="Checkout of the commit E1 ran")
    parser.add_argument("--out-root", type=Path, default=REPO / "results" / "e1" / "incidents")
    parser.add_argument("--run-id")
    parser.add_argument("--jobs", type=int, default=3)
    parser.add_argument("--reviewed", action="append", default=[], metavar="ID=detected|missed")
    parser.add_argument("--summary-dir", type=Path, help="Also write the table here")
    args = parser.parse_args(argv)
    frozen = args.frozen.resolve()
    cfg = load_config(CONFIG)
    tools, problems = resolve_tools(cfg)
    problems += check_frozen(frozen, cfg["kb_tag"])
    uv = shutil.which("uv") or ""
    if not uv:
        problems.append("uv is not on PATH")
    if problems:
        print("The incident study may not run:", *problems, sep="\n- ", file=sys.stderr)  # noqa: T201
        return 2
    reviewed = dict(item.split("=", 1) for item in args.reviewed)
    if not set(reviewed.values()) <= {"detected", "missed"}:
        parser.error("--reviewed takes ID=detected or ID=missed")

    run_id = args.run_id or new_run_id(REPO)
    run_dir = (args.out_root / run_id).resolve()
    run_dir.mkdir(parents=True)
    bl.offline_env(run_dir / "empty.kubeconfig")  # written once, before the threads start
    kb = kb_categories(frozen / "kb")
    sources = sorted(p for p in INCIDENTS.iterdir() if p.is_dir())
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        results = list(pool.map(lambda s: run_incident(s, run_dir, frozen, cfg, tools, kb, uv), sources))
    rows = [outcome_row(r, reviewed.get(r["incident"]["id"])) for r in results]

    command = "python -m experiments.e1.run_incidents " + " ".join(
        ["--frozen <checkout of 04e065d>", *(f"--reviewed {r}" for r in args.reviewed)]
    )
    manifest = build_manifest(
        REPO,
        experiment="E1-incidents",
        run_id=run_id,
        mode="final",
        kb_tag=cfg["kb_tag"],
        tool_versions={n: t.version_line for n, t in tools.items()},
        tool_sha256={n: t.sha256 or "" for n, t in tools.items()},
        seeds={f"PYTHONHASHSEED_{s}": int(s) for s in cfg["kubepulse"]["hash_seeds"]},
        config_path=CONFIG,
        extra={
            "kubepulse_git_sha": git(frozen, "rev-parse", "HEAD").stdout.strip(),
            "kb_version_reported": sorted({str(r["kb_version"]) for r in results}),
            "incident_files_commit": git(REPO, "rev-parse", SNAPSHOT_COMMIT).stdout.strip(),
            "runner_sha256": sha256_file(Path(__file__)),
            "reviewed": reviewed,
            "command": command,
        },
    )
    write_json(run_dir / "manifest.json", manifest)
    write_json(run_dir / "outcomes.json", rows)
    write_jsonl(run_dir / "units.jsonl", [u.to_dict() for r in results for u in r["units"]])
    write_jsonl(run_dir / "unmapped.jsonl", [m.to_dict() for r in results for m in r["unmapped"]])
    write_jsonl(
        run_dir / "tool-runs.jsonl",
        [{"input_id": r["incident"]["id"], **t.to_dict()} for r in results for t in r["runs"]],
    )
    write_tables(rows, run_dir, manifest)
    if args.summary_dir:
        if any(r["label"] == "review" or r["status"] != "ok" for r in rows):
            print("No summary written: an incident failed or needs a reading.", file=sys.stderr)  # noqa: T201
            return 1
        write_tables(rows, args.summary_dir, manifest)
    for r in rows:
        print(  # noqa: T201
            r["id"],
            r["status"],
            r["label"],
            *(f"{t}={len(v['candidates'])}/{v['units']}" for t, v in r["tools"].items()),
        )
    print(run_dir)  # noqa: T201 - the run directory, for scripts
    return 0


if __name__ == "__main__":
    sys.exit(main())
