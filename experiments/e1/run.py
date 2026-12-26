"""E1 runner: KubePulse, Pluto, kubent and kubepug on the same inputs; normalisation, determinism, cost.

    VIRTUAL_ENV= uv run --project core python -m experiments.e1.run --dev      # synthetic inputs only
    VIRTUAL_ENV= uv run --project core python -m experiments.e1.run --final    # gates, then evaluation inputs

`--dev` (the default) generates seeded synthetic snapshots into the run directory and never reads
evaluation data; its outputs are not reportable. `--final` first runs `experiments/common/gates.py`
(clean tree, no mutating steps, the committed and frozen PREREG E1 section, `kb/` equal to the `kb-v*` tag)
and refuses on any failure; the refusal is recorded in the run directory too.

Run directory: `results/e1/<dev|final>/<run-id>/` (data-formats §7) with `manifest.json`, `gates.json`,
`inputs.json`, `tool-runs.jsonl`, `units.jsonl`, `unmapped.jsonl`, `ground-truth.jsonl`, `kb-entries.jsonl`,
`determinism.json`, `cost.jsonl`, `result.json`, `runner.log`, per-input outputs under `inputs/`, and
`analysis/` (written by `experiments/e1/analyze.py` unless `--no-analyze`). Failed inputs stay listed with a
note; nothing is dropped.

No step contacts a cluster: every tool runs with an empty kubeconfig (`baselines.offline_env`).
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import shutil
import subprocess
import sys
import time
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from experiments.common import gates as gates_mod
from experiments.common.manifest import build_manifest, sha256_file, write_json, write_jsonl
from experiments.common.normalize import (
    BASELINES,
    KBInfo,
    Unit,
    Unmapped,
    baseline_units,
    from_kubepulse,
    kb_categories,
    merge_units,
)
from experiments.e1 import baselines as bl
from experiments.e1 import groundtruth, synth, views
from experiments.e1.determinism import document_hash, findings_hash, units_hash

REPO = Path(__file__).resolve().parents[2]
CONFIG = Path(__file__).resolve().parent / "config.yaml"
EXE = ".exe" if sys.platform == "win32" else ""
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


@dataclass
class InputSpec:
    id: str
    scenario: str
    run: str | None
    role: str
    kind: str  # snapshot | manifests
    path: Path
    target: str
    condition: str
    gt_spec: str | list[Any]
    scenario_yaml: Path | None = None
    current: str | None = None
    namespace_wildcard: bool = False
    negative: bool = False
    excluded: str | None = None
    group: str = "tier1"
    expected: list[dict[str, Any]] = field(default_factory=list)

    def record(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "scenario": self.scenario,
            "run": self.run,
            "role": self.role,
            "kind": self.kind,
            "path": _rel(self.path),
            "target": self.target,
            "current": self.current,
            "condition": self.condition,
            "ground_truth": self.gt_spec,
            "scenario_yaml": _rel(self.scenario_yaml) if self.scenario_yaml else None,
            "scenario_yaml_sha256": sha256_file(self.scenario_yaml)
            if self.scenario_yaml and self.scenario_yaml.is_file()
            else None,
            "namespace_wildcard": self.namespace_wildcard,
            "negative": self.negative,
            "group": self.group,
            "excluded": self.excluded,
        }


@dataclass
class Tool:
    name: str
    path: Path
    version: str
    version_line: str
    sha256: str | None


@dataclass
class Ctx:
    mode: str
    run_dir: Path
    cfg: dict[str, Any]
    kb: dict[str, KBInfo]
    tools: dict[str, Tool]
    uv: str
    kubeconfig: Path
    log: Any


def _rel(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return path.resolve().relative_to(REPO).as_posix()
    except ValueError:
        return path.as_posix()


def _safe(input_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "__", input_id)


def log_to(path: Path) -> Any:
    fh = path.open("a", encoding="utf-8")

    def log(msg: str) -> None:
        line = f"{datetime.now(UTC).strftime('%H:%M:%S')} {msg}"
        print(line, file=sys.stderr, flush=True)  # noqa: T201 - progress on stderr
        fh.write(line + "\n")
        fh.flush()

    return log


# ---------------------------------------------------------------- tools


def resolve_tools(cfg: Mapping[str, Any]) -> tuple[dict[str, Tool], list[str]]:
    """The pinned baseline binaries with their version line and sha256. Problems are returned, not raised."""
    tools: dict[str, Tool] = {}
    problems: list[str] = []
    for name in BASELINES:
        spec = cfg["baselines"][name]
        path = REPO / f"{spec['binary']}{EXE}"
        pinned = str(spec["version"]).lstrip("v")
        if not path.is_file():
            problems.append(f"{name}: {_rel(path)} missing (run `bash hack/tools.sh baselines`)")
            tools[name] = Tool(name, path, str(spec["version"]), "", None)
            continue
        text = _version_text([str(path), *spec["version_args"]])
        line = next((ln for ln in text.splitlines() if pinned in ln), "")
        if not line:
            problems.append(f"{name}: version output does not name {spec['version']}")
        tools[name] = Tool(name, path, str(spec["version"]), line.strip(), sha256_file(path))
    db = REPO / cfg["baselines"]["kubepug"]["database"]
    if not db.is_file():
        problems.append(f"kubepug database {_rel(db)} missing")
    elif sha256_file(db) != cfg["baselines"]["kubepug"]["database_sha256"]:
        problems.append(f"kubepug database {_rel(db)} sha256 differs from config")
    return tools, problems


def _version_text(cmd: Sequence[str]) -> str:
    try:
        res = subprocess.run(  # noqa: S603 - pinned binaries
            list(cmd),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env=bl.offline_env(Path(_scratch_kubeconfig())),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"error: {exc}"
    return _ANSI.sub("", res.stdout + "\n" + res.stderr)


def _scratch_kubeconfig() -> str:
    import tempfile

    path = Path(tempfile.gettempdir()) / "kubepulse-e1-empty.kubeconfig"
    if not path.is_file():
        path.write_text(bl.EMPTY_KUBECONFIG, encoding="utf-8")
    return str(path)


def kubepulse_version(uv: str) -> str:
    try:
        res = subprocess.run(  # noqa: S603
            [uv, "run", "--frozen", "kubepulse", "version"],
            cwd=REPO / "core",
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
            env=bl.kubepulse_env(Path(_scratch_kubeconfig()), source_date_epoch=0, hash_seed=0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"error: {exc}"
    return (res.stdout.splitlines() or ["?"])[0].strip()


# ---------------------------------------------------------------- inputs


def final_inputs(cfg: Mapping[str, Any], kb: Mapping[str, KBInfo]) -> list[InputSpec]:
    specs: list[InputSpec] = []
    for slug, sc in cfg["scenarios"].items():
        scenario_yaml = REPO / "scenarios" / slug / "scenario.yaml"
        target = str(sc["target"])
        group = str(sc.get("group") or "tier1")
        runs_root = REPO / str(sc.get("runs_root") or "results/scenarios")
        for run, reason in (sc.get("excluded_runs") or {}).items():
            specs.append(
                InputSpec(
                    f"{slug}/{run}",
                    slug,
                    run,
                    "excluded",
                    "snapshot",
                    runs_root / slug / run,
                    target,
                    f"{slug}/excluded",
                    [],
                    scenario_yaml,
                    excluded=str(reason),
                    group=group,
                )
            )
        for item in sc.get("inputs") or []:
            for role in item["roles"]:
                for run in sc["runs"].get(role) or []:
                    path = runs_root / slug / run / item["snapshot"]
                    spec = InputSpec(
                        f"{slug}/{run}/{item['snapshot']}",
                        slug,
                        run,
                        role,
                        "snapshot",
                        path,
                        target,
                        f"{slug}/{item['condition']}",
                        item["ground_truth"],
                        scenario_yaml,
                        negative=bool(item.get("negative")),
                        group=group,
                    )
                    if not (path / "meta.json").is_file():
                        spec.excluded = f"snapshot missing: {_rel(path)} has no meta.json (exclusion X1)"
                    specs.append(spec)
        for item in sc.get("manifests") or []:
            path = REPO / item["path"]
            spec = InputSpec(
                f"{slug}/{item['condition']}",
                slug,
                None,
                item["role"],
                "manifests",
                path,
                target,
                f"{slug}/{item['condition']}",
                item["ground_truth"],
                scenario_yaml,
                current=str(item["current"]),
                namespace_wildcard=bool(cfg.get("manifest_namespace_wildcard")),
                negative=bool(item.get("negative")),
                group=group,
            )
            if not path.is_dir():
                spec.excluded = f"manifests missing: {_rel(path)} (exclusion X1)"
            specs.append(spec)
    for spec in specs:
        if spec.excluded is None:
            spec.expected = groundtruth.from_scenario(
                spec.scenario_yaml or Path(), spec.gt_spec, input_id=spec.id, target=spec.target, kb=kb
            )
    return specs


def dev_inputs(cfg: Mapping[str, Any], run_dir: Path, kb: Mapping[str, KBInfo]) -> list[InputSpec]:
    specs: list[InputSpec] = []
    for item in cfg["dev"]["inputs"]:
        out = run_dir / "dev-inputs" / _safe(item["id"])
        info = synth.write_synthetic(
            out,
            int(item["objects"]),
            int(item["seed"]),
            plants=item.get("plants") or [],
            server_version=item.get("server_version"),
            target=item.get("target"),
        )
        role = item["role"]
        spec = InputSpec(
            item["id"],
            "synthetic",
            None,
            role,
            "snapshot",
            out / "snapshot",
            info["target"],
            item["id"],
            info["expected"],
            negative=bool(item.get("negative")),
        )
        spec.expected = groundtruth.expected_units(
            info["expected"], input_id=spec.id, target=spec.target, kb=kb, source="synthetic.json"
        )
        specs.append(spec)
        if item.get("manifests") and (out / "manifests").is_dir():
            mid = f"{item['id']}/manifests"
            mspec = InputSpec(
                mid,
                "synthetic",
                None,
                role,
                "manifests",
                out / "manifests",
                info["target"],
                mid,
                info["manifest_expected"],
                current=info["current"],
                namespace_wildcard=bool(cfg.get("manifest_namespace_wildcard")),
            )
            mspec.expected = groundtruth.expected_units(
                info["manifest_expected"], input_id=mid, target=mspec.target, kb=kb, source="synthetic.json"
            )
            specs.append(mspec)
    return specs


# ---------------------------------------------------------------- one input


def run_kubepulse(
    ctx: Ctx, spec: InputSpec, in_dir: Path, view: str, seed: int, rep: int
) -> tuple[bl.ToolRun, Any]:
    out = in_dir / f"kubepulse.{rep}.json"
    out.unlink(missing_ok=True)
    readiness = bool(ctx.cfg["kubepulse"]["include_readiness"])
    if spec.kind == "snapshot":
        argv = bl.kubepulse_snapshot_cmd(
            ctx.uv, spec.path.resolve(), spec.target, readiness=readiness, out=out.resolve()
        )
    else:
        argv = bl.kubepulse_manifests_cmd(
            ctx.uv,
            (in_dir / "manifests").resolve(),
            spec.target,
            spec.current or "",
            readiness=readiness,
            out=out.resolve(),
        )
    env = bl.kubepulse_env(
        ctx.kubeconfig, source_date_epoch=int(ctx.cfg["kubepulse"]["source_date_epoch"]), hash_seed=seed
    )
    run = bl.run_tool(
        "kubepulse",
        view,
        argv,
        cwd=REPO / "core",
        env=env,
        out_dir=in_dir,
        timeout_s=float(ctx.cfg["baselines"]["timeout_s"]),
        stem=f"kubepulse.{rep}",
    )
    doc = None
    if run.status == "ok" and run.exit_code in (0, 3) and out.is_file():
        try:
            doc = json.loads(out.read_text(encoding="utf-8"))
        except ValueError as exc:
            run.status, run.note = "failed", f"report is not JSON: {exc}"
    elif run.status == "ok":
        err = (in_dir / run.stderr_file).read_text(encoding="utf-8", errors="replace").strip()
        run.status, run.note = "failed", f"exit {run.exit_code}: {err[-500:]}"
    return run, doc


def baseline_argv(ctx: Ctx, tool: str, view_dir: Path, files: Sequence[str], target: str) -> list[str]:
    binary = ctx.tools[tool].path
    if tool == "pluto":
        return bl.pluto_cmd(binary, target)
    if tool == "kubent":
        return bl.kubent_cmd(binary, files, target)
    db = (REPO / ctx.cfg["baselines"]["kubepug"]["database"]).resolve()
    return bl.kubepug_cmd(binary, ".", target, db)


def process_input(
    ctx: Ctx, spec: InputSpec
) -> tuple[dict[str, Any], list[Unit], list[Unmapped], list[dict[str, Any]]]:
    in_dir = ctx.run_dir / "inputs" / _safe(spec.id)
    in_dir.mkdir(parents=True, exist_ok=True)
    record = spec.record()
    runs: list[bl.ToolRun] = []
    units: list[Unit] = []
    unmapped: list[Unmapped] = []
    det: dict[str, Any] = {}
    notes: list[str] = []

    # The input itself: identity and checksums.
    if spec.kind == "snapshot":
        meta = json.loads((spec.path / "meta.json").read_text(encoding="utf-8"))
        record["snapshot"] = {
            "id": meta.get("id"),
            "source": meta.get("source"),
            "server_version": meta.get("server_version"),
            "collected_at": meta.get("collected_at"),
            "sha256": {
                n: sha256_file(spec.path / n)
                for n in ("meta.json", "objects.jsonl", "nodefacts.jsonl", "helm-releases.jsonl")
                if (spec.path / n).is_file()
            },
        }
        view_infos = views.materialize_snapshot(spec.path, in_dir / "views")
        kp_view = "snapshot"
    else:
        view_infos = [views.copy_manifests(spec.path, in_dir)]
        kp_view = "manifests"
    record["views"] = [v.to_dict() for v in view_infos]

    # KubePulse: two fresh processes with different hash seeds.
    seeds = [int(s) for s in ctx.cfg["kubepulse"]["hash_seeds"]]
    docs = []
    for rep, seed in enumerate(seeds, start=1):
        run, doc = run_kubepulse(ctx, spec, in_dir, kp_view, seed, rep)
        runs.append(run)
        docs.append(doc)
    if docs[0] is not None:
        u, m = from_kubepulse(docs[0], input_id=spec.id, view=kp_view, target=spec.target, kb=ctx.kb)
        units += u
        unmapped += m
        record["kubepulse"] = {
            "findings": len(docs[0].get("findings") or []),
            "errors": len(docs[0].get("errors") or []),
            "error_kinds": _count(e.get("error") for e in docs[0].get("errors") or []),
            "coverage": {
                k: (len(v) if isinstance(v, list) else v) for k, v in (docs[0].get("coverage") or {}).items()
            },
            "kb_version": docs[0].get("kb_version"),
            "current_version": docs[0].get("current_version"),
        }
    else:
        notes.append("kubepulse produced no report")
    det["kubepulse"] = {
        "hash_seeds": seeds,
        "findings_hashes": [findings_hash(d) if d is not None else None for d in docs],
        "document_hashes": [document_hash(d) if d is not None else None for d in docs],
    }
    det["kubepulse"]["equal"] = (
        all(d is not None for d in docs) and len(set(det["kubepulse"]["findings_hashes"])) == 1
    )

    # Baselines on every view, twice each.
    env = bl.offline_env(ctx.kubeconfig)
    for tool in BASELINES:
        tool_hashes: list[list[str]] = [[], []]
        for info in view_infos:
            view_dir = in_dir / ("views" if spec.kind == "snapshot" else "") / info.directory
            if not info.files:
                runs.append(bl.skipped(tool, info.view, "empty view: no objects to scan"))
                continue
            if not ctx.tools[tool].sha256:
                runs.append(bl.skipped(tool, info.view, "binary missing"))
                notes.append(f"{tool} missing")
                continue
            argv = baseline_argv(ctx, tool, view_dir, info.files, spec.target)
            for rep in (1, 2):
                run = bl.run_tool(
                    tool,
                    info.view,
                    argv,
                    cwd=view_dir,
                    env=env,
                    out_dir=in_dir / "out",
                    timeout_s=float(ctx.cfg["baselines"]["timeout_s"]),
                    stem=f"{tool}.{info.view}.{rep}",
                )
                runs.append(run)
                if run.status != "ok":
                    notes.append(f"{tool} {info.view} rep {rep}: {run.note}")
                    continue
                stdout = (in_dir / "out" / run.stdout_file).read_text(encoding="utf-8", errors="replace")
                u, m = baseline_units(tool, stdout, input_id=spec.id, view=info.view, target=spec.target)
                tool_hashes[rep - 1] += ["\t".join((info.view, *x.key)) for x in u]
                if rep == 1:
                    units += u
                    unmapped += m
        det[tool] = {
            "units_hashes": [units_hash([[h] for h in hs]) for hs in tool_hashes],
        }
        det[tool]["equal"] = det[tool]["units_hashes"][0] == det[tool]["units_hashes"][1]

    failed = [r for r in runs if r.status == "failed"]
    record["status"] = (
        "ok" if not failed and docs[0] is not None else ("partial" if docs[0] is not None else "failed")
    )
    record["note"] = "; ".join(notes)
    record["determinism"] = det
    record["expected"] = len(spec.expected)
    run_rows = [{"input_id": spec.id, **r.to_dict()} for r in runs]
    return record, merge_units(units), unmapped, run_rows


def _count(values: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[str(v)] = out.get(str(v), 0) + 1
    return dict(sorted(out.items()))


# ---------------------------------------------------------------- cost


def probe(ctx: Ctx, snapshot: Path, target: str, work: Path, *, seed: int, stem: str) -> dict[str, Any]:
    metrics = work / f"{stem}.metrics.json"
    report = work / f"{stem}.findings.json"
    metrics.unlink(missing_ok=True)
    argv = [
        ctx.uv,
        "run",
        "--frozen",
        "python",
        str((REPO / "experiments" / "e1" / "costprobe.py").resolve()),
        str(metrics.resolve()),
        "--",
        "analyze",
        "--snapshot",
        str(snapshot.resolve()),
        "--target",
        target,
        "--format",
        "json",
        "--out",
        str(report.resolve()),
    ]
    if ctx.cfg["kubepulse"]["include_readiness"]:
        argv.insert(argv.index("--format"), "--include-readiness")
    env = bl.kubepulse_env(
        ctx.kubeconfig, source_date_epoch=int(ctx.cfg["kubepulse"]["source_date_epoch"]), hash_seed=seed
    )
    run = bl.run_tool(
        "kubepulse-cost", stem, argv, cwd=REPO / "core", env=env, out_dir=work, timeout_s=3600, stem=stem
    )
    row: dict[str, Any] = {
        "process_wall_s": run.wall_s,
        "exit_code": run.exit_code,
        "status": run.status,
        "note": run.note,
    }
    if metrics.is_file():
        row.update(json.loads(metrics.read_text(encoding="utf-8")))
    else:
        row["status"] = "failed"
        row["note"] = (row["note"] + "; no metrics").strip("; ")
    if report.is_file():
        try:
            doc = json.loads(report.read_text(encoding="utf-8"))
            row["findings_hash"] = findings_hash(doc)
            row["n_findings"] = len(doc.get("findings") or [])
        except ValueError:
            row["status"] = "failed"
        report.unlink()
    return row


def cost_series(
    ctx: Ctx, cost_cfg: Mapping[str, Any], sizes: Sequence[int], reps: int, targets: Sequence[str]
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    work = ctx.run_dir / "cost-work"
    for size in sizes:
        seed = int(ctx.cfg["cost"]["seeds"][str(size)])
        gen_dir = work / f"synthetic-{size}"
        ctx.log(f"cost: generating {size} objects (seed {seed})")
        t0 = time.perf_counter()
        info = synth.write_synthetic(
            gen_dir, size, seed, server_version=str(ctx.cfg["cost"]["server_version"])
        )
        gen_s = time.perf_counter() - t0
        objects_bytes = (gen_dir / "snapshot" / "objects.jsonl").stat().st_size
        for target in targets:
            for rep in range(0, reps + 1):  # rep 0 is the pre-registered warm-up, recorded and not summarised
                ctx.log(f"cost: {size} objects, target {target}, rep {rep}")
                row = probe(
                    ctx, gen_dir / "snapshot", target, work, seed=rep + 1, stem=f"cost-{size}-{target}-{rep}"
                )
                rows.append(
                    {
                        "series": "synthetic",
                        "input_id": f"synthetic-{size}",
                        "objects": size,
                        "seed": seed,
                        "snapshot_id": info["snapshot_id"],
                        "objects_bytes": objects_bytes,
                        "generate_s": round(gen_s, 3),
                        "target": target,
                        "rep": rep,
                        "warmup": rep == 0,
                        "hash_seed": rep + 1,
                        **row,
                    }
                )
        shutil.rmtree(gen_dir, ignore_errors=True)  # disk: 50k objects are about 65 MB
    return rows


def cost_real(ctx: Ctx, specs: Sequence[InputSpec], reps: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    work = ctx.run_dir / "cost-work"
    for spec in specs:
        if spec.excluded or spec.kind != "snapshot":
            continue
        objects = sum(1 for _ in (spec.path / "objects.jsonl").open(encoding="utf-8"))
        for rep in range(0, reps + 1):
            ctx.log(f"cost: {spec.id} rep {rep}")
            row = probe(ctx, spec.path, spec.target, work, seed=rep + 1, stem=f"cost-{_safe(spec.id)}-{rep}")
            rows.append(
                {
                    "series": "real",
                    "input_id": spec.id,
                    "objects": objects,
                    "seed": None,
                    "objects_bytes": (spec.path / "objects.jsonl").stat().st_size,
                    "target": spec.target,
                    "rep": rep,
                    "warmup": rep == 0,
                    "hash_seed": rep + 1,
                    **row,
                }
            )
    return rows


# ---------------------------------------------------------------- main


def load_config(path: Path) -> dict[str, Any]:
    cfg = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict) or cfg.get("format") != "kubepulse-e1-config/v1":
        raise SystemExit(f"{path}: not a kubepulse-e1-config/v1 file")
    return cfg


def new_run_id(repo: Path) -> str:
    sha = gates_mod.git(repo, "rev-parse", "--short=12", "HEAD", check=False).stdout.strip() or "nogit"
    dirty = gates_mod.git(repo, "status", "--porcelain", check=False).stdout.strip()
    return f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}-{sha}{'-dirty' if dirty else ''}"


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dev", action="store_true", help="synthetic inputs only, no gates (default)")
    mode.add_argument("--final", action="store_true", help="run the gates, then the pre-registered inputs")
    p.add_argument("--config", type=Path, default=CONFIG)
    p.add_argument("--out-root", type=Path, default=REPO / "results" / "e1")
    p.add_argument("--run-id")
    p.add_argument("--skip-cost", action="store_true", help="no cost measurement (recorded in result.json)")
    p.add_argument("--no-analyze", action="store_true", help="do not run analyze.py at the end")
    args = p.parse_args(argv)
    run_mode = "final" if args.final else "dev"

    cfg = load_config(args.config)
    run_id = args.run_id or new_run_id(REPO)
    run_dir = args.out_root / run_mode / run_id
    if run_dir.exists():
        raise SystemExit(f"{run_dir} exists; pick another --run-id")
    run_dir.mkdir(parents=True)
    log = log_to(run_dir / "runner.log")
    log(f"E1 {run_mode} run {run_id} -> {_rel(run_dir)}")

    gate_results = gates_mod.run_gates(REPO, "E1", mutating=False, kb_tag=str(cfg["kb_tag"]))
    gates_mod.write_gates_json(run_dir / "gates.json", gate_results, mode=run_mode)
    for g in gate_results:
        log(f"gate {g.name}: {'pass' if g.passed else 'FAIL'} - {g.detail}")
    if run_mode == "final":
        try:
            gates_mod.require(gate_results)
        except gates_mod.GateError as exc:
            write_json(
                run_dir / "result.json",
                {
                    "experiment": "E1",
                    "mode": run_mode,
                    "status": "refused",
                    "pass": None,
                    "note": f"gates refused: {exc}",
                },
            )
            log(f"refused: {exc}")
            return 2

    uv = shutil.which("uv")
    if uv is None:
        raise SystemExit("uv not found on PATH")
    tools, problems = resolve_tools(cfg)
    for msg in problems:
        log(f"tools: {msg}")
    if problems and run_mode == "final":
        write_json(
            run_dir / "result.json",
            {
                "experiment": "E1",
                "mode": run_mode,
                "status": "refused",
                "pass": None,
                "note": "; ".join(problems),
            },
        )
        return 2

    kb_dir = REPO / "kb"
    kb = kb_categories(kb_dir)
    write_jsonl(run_dir / "kb-entries.jsonl", [vars(v) for _, v in sorted(kb.items())])

    tool_versions = {name: t.version_line or f"{t.version} (not verified)" for name, t in tools.items()}
    tool_versions["kubepulse"] = kubepulse_version(uv)
    tool_versions["uv"] = _version_text([uv, "--version"]).strip().splitlines()[0]
    tool_versions["python"] = platform.python_version()
    tool_sha = {name: t.sha256 or "missing" for name, t in tools.items()}
    tool_sha["kubepug-database"] = sha256_file(REPO / cfg["baselines"]["kubepug"]["database"])
    cost_cfg = cfg["cost"] if run_mode == "final" else {**cfg["cost"], **cfg["dev"]["cost"]}
    sizes = [int(s) for s in cost_cfg["sizes"]]
    seeds = {f"cost-{s}": int(cfg["cost"]["seeds"][str(s)]) for s in sizes}
    if run_mode == "dev":
        seeds.update({f"dev-{i['id']}": int(i["seed"]) for i in cfg["dev"]["inputs"]})
    manifest = build_manifest(
        REPO,
        experiment="E1",
        run_id=run_id,
        mode=run_mode,
        kb_tag=str(cfg["kb_tag"]),
        tool_versions=tool_versions,
        tool_sha256=tool_sha,
        seeds=seeds,
        config_path=args.config,
        extra={
            "kb_tag_commit": next(
                (g.data.get("tag_commit") for g in gate_results if g.name == "kb_tag"), None
            ),
            "tool_paths": {n: _rel(t.path) for n, t in tools.items()},
            "kubepug_database": cfg["baselines"]["kubepug"]["database_source"],
            "hash_seeds": cfg["kubepulse"]["hash_seeds"],
            "source_date_epoch": cfg["kubepulse"]["source_date_epoch"],
            "cluster_access": "none (empty KUBECONFIG for every process)",
        },
    )
    write_json(run_dir / "manifest.json", manifest)

    kubeconfig = run_dir / "empty.kubeconfig"
    ctx = Ctx(run_mode, run_dir, cfg, kb, tools, uv, kubeconfig, log)
    specs = final_inputs(cfg, kb) if run_mode == "final" else dev_inputs(cfg, run_dir, kb)

    records: list[dict[str, Any]] = []
    all_units: list[Unit] = []
    all_unmapped: list[Unmapped] = []
    tool_rows: list[dict[str, Any]] = []
    expected_rows: list[dict[str, Any]] = []
    for spec in specs:
        if spec.excluded:
            log(f"input {spec.id}: excluded ({spec.excluded})")
            records.append({**spec.record(), "status": "excluded", "note": spec.excluded})
            continue
        log(f"input {spec.id} (target {spec.target}, {spec.role})")
        expected_rows += spec.expected
        try:
            record, units, unmapped, rows = process_input(ctx, spec)
        except Exception as exc:  # noqa: BLE001 - a failed input is recorded, never dropped
            log(f"input {spec.id}: FAILED {exc.__class__.__name__}: {exc}")
            records.append(
                {
                    **spec.record(),
                    "status": "failed",
                    "note": f"{exc.__class__.__name__}: {exc}",
                    "traceback": traceback.format_exc(),
                }
            )
            continue
        records.append(record)
        all_units += units
        all_unmapped += unmapped
        tool_rows += rows
        log(f"input {spec.id}: {record['status']}, {len(units)} units, {len(unmapped)} unmapped")

    write_json(run_dir / "inputs.json", records)
    write_jsonl(run_dir / "units.jsonl", [u.to_dict() for u in all_units])
    write_jsonl(run_dir / "unmapped.jsonl", [u.to_dict() for u in all_unmapped])
    write_jsonl(run_dir / "ground-truth.jsonl", expected_rows)
    write_jsonl(run_dir / "tool-runs.jsonl", tool_rows)
    write_json(
        run_dir / "determinism.json", {r["id"]: r.get("determinism") for r in records if r.get("determinism")}
    )

    cost_rows: list[dict[str, Any]] = []
    if not args.skip_cost:
        targets = [str(t) for t in cost_cfg["targets"]]
        cost_rows += cost_series(ctx, cost_cfg, sizes, int(cost_cfg["repetitions"]), targets)
        if run_mode == "final" and cfg["cost"].get("real_snapshots"):
            cost_rows += cost_real(ctx, specs, int(cfg["cost"]["real_repetitions"]))
        shutil.rmtree(run_dir / "cost-work", ignore_errors=True)
    write_jsonl(run_dir / "cost.jsonl", cost_rows)

    failed = [r["id"] for r in records if r["status"] == "failed"]
    partial = [r["id"] for r in records if r["status"] == "partial"]
    excluded = [{"id": r["id"], "reason": r["note"]} for r in records if r["status"] == "excluded"]
    status = "complete" if not failed and not partial else "partial"
    write_json(
        run_dir / "result.json",
        {
            "experiment": "E1",
            "mode": run_mode,
            "status": status,
            "pass": None,
            "inputs": len(records),
            "failed": failed,
            "partial": partial,
            "excluded": excluded,
            "cost": "skipped (--skip-cost)" if args.skip_cost else f"{len(cost_rows)} rows",
            "note": "dev run: synthetic inputs, not reportable" if run_mode == "dev" else "",
        },
    )
    log(f"done: {status}; {len(failed)} failed, {len(partial)} partial, {len(excluded)} excluded")

    if not args.no_analyze:
        from experiments.e1 import analyze

        analyze.analyze_run(run_dir)
        log(f"analysis written to {_rel(run_dir / 'analysis')}")
    print(run_dir)  # noqa: T201 - the run directory, for scripts
    return 0 if status == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
