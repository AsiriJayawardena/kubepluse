"""E2 run harness: one slot of the frozen schedule, or one development run.

    VIRTUAL_ENV= uv run --project core python -m experiments.e2.run --plan
    VIRTUAL_ENV= uv run --project core python -m experiments.e2.run --final --slot 1
    VIRTUAL_ENV= uv run --project core python -m experiments.e2.run --dev --scenario S7 [--control]
                                                                    [--warmup-s N] [--run-id dev-...]

`--final` runs the gates (experiments/common/gates.py) and refuses to start when one fails. Every run is
`scenarios/run.sh <scenario> --with-kubepulse` on a cluster that the run creates and deletes; the sandbox
check is the runner's own (`require_sandbox_context`), and nothing here calls kubectl.

**The dashboard token.** Each run gets a fresh random token. It reaches the install script and the
read-only API client through the environment, is never printed, and dies with the cluster. After a run the
whole run directory is searched for it; a hit stops the slot.

**Replacements** (PREREG E2.9). A run that the runner itself marks not reportable, or in which the action
did not have its expected effect on the scenario's own probe, is repeated once as `<id>-r1` at the end of
the slot. The decision reads `reportable`, `impact_observed` and `impact_expected` only, never a detection.

Output: `results/scenarios/<slug>/<run-id>/` per run, and `results/e2/<final|dev>/slot-<n>/` with
`gates.json`, `manifest.json` and `runs.jsonl`.
"""

from __future__ import annotations

import argparse
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import yaml

from experiments.common import gates, manifest

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / gates.E2_CONFIG_REL
TOKEN_ENV = "KUBEPULSE_DASHBOARD_TOKEN"  # noqa: S105 - the variable's name, not a token


def say(line: str) -> None:
    """One progress line, shown at once: a slot runs detached for hours and its log is followed."""
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def load_config(path: Path = CONFIG) -> dict[str, Any]:
    config: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return config


def contexts(config: dict[str, Any], runs: list[dict[str, Any]]) -> list[str]:
    """The kube contexts that `runs` create and delete."""
    return sorted({config["scenarios"][r["scenario"]].get("context", config["context"]) for r in runs})


def run_dir(config: dict[str, Any], scenario: str, run_id: str, repo: Path = REPO) -> Path:
    return repo / "results" / "scenarios" / config["scenarios"][scenario]["slug"] / run_id


def needs_replacement(result: dict[str, Any] | None) -> str | None:
    """Why a run must be repeated (PREREG E2.9), or None. Never looks at a detection."""
    if result is None:
        return "the run wrote no result.json"
    if result.get("reportable") is not True:
        return f"not reportable: {result.get('not_reportable_reason')}"
    if result.get("impact_observed") != result.get("impact_expected"):
        return "the action did not have its expected effect on the scenario's probe"
    return None


def leaked_files(directory: Path, token: str) -> list[str]:
    needle = token.encode()
    return [
        p.relative_to(directory).as_posix()
        for p in sorted(directory.rglob("*"))
        if p.is_file() and needle in p.read_bytes()
    ]


def command(config: dict[str, Any], scenario: str, mode: str, run_id: str) -> list[str]:
    cmd = ["bash", "scenarios/run.sh", f"scenarios/{config['scenarios'][scenario]['slug']}"]
    cmd += ["--with-kubepulse", "--run-id", run_id]
    return [*cmd, "--control"] if mode == "control" else cmd


def execute(config: dict[str, Any], run: dict[str, Any], *, warmup_s: int) -> dict[str, Any]:
    """One scenario run. Returns the row for runs.jsonl."""
    scenario, mode, run_id = run["scenario"], run["mode"], run["id"]
    out = run_dir(config, scenario, run_id)
    if out.exists():
        raise SystemExit(f"{out} already exists; a run id is used once")
    token = secrets.token_urlsafe(32)
    extra = config["scenarios"][scenario].get("env", {})
    load = "1" if config["background_load"] else "0"
    env = {**os.environ, **extra, TOKEN_ENV: token}
    env |= {"KP_WARMUP_S": str(warmup_s), "KP_BACKGROUND_LOAD": load}
    say(f"[{manifest.utc_now()}] {run_id}: {scenario} {mode}, warm-up {warmup_s} s, background load {load}")
    started, t0 = manifest.utc_now(), time.monotonic()
    code = subprocess.run(  # noqa: S603 - fixed command, ids from the frozen schedule
        command(config, scenario, mode, run_id), cwd=REPO, env=env, check=False
    ).returncode
    result_path = out / "result.json"
    result = yaml.safe_load(result_path.read_text(encoding="utf-8")) if result_path.is_file() else None
    leaks = leaked_files(out, token) if out.is_dir() else []
    row = {
        **run,
        "started_at": started,
        "duration_s": round(time.monotonic() - t0, 1),
        "exit_code": code,
        "reportable": (result or {}).get("reportable"),
        "impact_observed": (result or {}).get("impact_observed"),
        "impact_expected": (result or {}).get("impact_expected"),
        "replace_reason": needs_replacement(result),
        "token_leaks": leaks,
    }
    say(f"[{manifest.utc_now()}] {run_id}: exit {code}, replace: {row['replace_reason']}")
    if leaks:
        raise SystemExit(f"{run_id}: the dashboard token was written to {leaks}; stopping")
    return row


def run_slot(config: dict[str, Any], slot: dict[str, Any], out: Path) -> list[dict[str, Any]]:
    warmup_s = int(config["warmup_s"])
    rows: list[dict[str, Any]] = []
    for run in slot["runs"]:
        rows.append(execute(config, run, warmup_s=warmup_s))
        manifest.write_jsonl(out / "runs.jsonl", rows)
    for row in [r for r in rows if r["replace_reason"]]:
        again = {"id": f"{row['id']}-r1", "scenario": row["scenario"], "mode": row["mode"]}
        rows.append({**execute(config, again, warmup_s=warmup_s), "replaces": row["id"]})
        manifest.write_jsonl(out / "runs.jsonl", rows)
    return rows


def slot_manifest(config_path: Path, *, run_id: str, mode: str, extra: dict[str, Any]) -> dict[str, Any]:
    tools = {
        "docker": manifest.tool_version(["docker", "version", "--format", "{{.Server.Version}}"]),
        "kind": manifest.tool_version(["kind", "version"]),
        "kubectl": manifest.tool_version(["kubectl", "version", "--client"]),
        "helm": manifest.tool_version(["helm", "version", "--short"]),
    }
    doc = manifest.build_manifest(
        REPO,
        experiment="E2",
        run_id=run_id,
        mode=mode,
        kb_tag=None,
        tool_versions=tools,
        tool_sha256={},
        seeds={},
        config_path=config_path,
        extra=extra,
    )
    doc["detectors_sha256"] = manifest.sha256_file(REPO / gates.E2_DETECTORS_REL)
    return doc


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m experiments.e2.run", description=__doc__.splitlines()[0])  # type: ignore[union-attr]
    how = p.add_mutually_exclusive_group(required=True)
    how.add_argument("--plan", action="store_true", help="print the frozen schedule and exit")
    how.add_argument("--check-gates", action="store_true", help="run the gates and exit")
    how.add_argument("--final", action="store_true", help="gates, then one slot of the schedule")
    how.add_argument("--dev", action="store_true", help="one development run, never an evaluation run")
    p.add_argument("--slot", type=int)
    p.add_argument("--scenario")
    p.add_argument("--control", action="store_true")
    p.add_argument("--warmup-s", type=int, default=None)
    p.add_argument("--run-id")
    p.add_argument("--machine", default="", help="a note on the machine for the manifest (size, region)")
    a = p.parse_args(argv)
    config = load_config()

    if a.plan:
        for slot in config["schedule"]:
            say(f"slot {slot['slot']}: " + ", ".join(r["id"] for r in slot["runs"]))
        return 0

    if a.dev:
        if a.scenario not in config["scenarios"]:
            p.error("--dev needs --scenario, one of " + ", ".join(config["scenarios"]))
        mode = "control" if a.control else "fault"
        run_id = a.run_id or f"dev-{mode}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
        if not run_id.startswith("dev-"):
            p.error("a development run id starts with dev-")
        warmup_s = int(config["warmup_s"]) if a.warmup_s is None else a.warmup_s
        row = execute(config, {"id": run_id, "scenario": a.scenario, "mode": mode}, warmup_s=warmup_s)
        return 0 if row["replace_reason"] is None else 1

    if a.warmup_s is not None or a.run_id or a.scenario or a.control:
        p.error("--final takes its runs and its warm-up from the frozen config")
    planned = [r for s in config["schedule"] if a.slot in (None, s["slot"]) for r in s["runs"]]
    first, *others = contexts(config, planned) or [config["context"]]
    results = gates.run_gates(REPO, "E2", mutating=True, context=first)
    results += [gates.gate_sandbox_context(REPO, mutating=True, context=c) for c in others]
    for g in results:
        say(f"gate {g.name}: {'pass' if g.passed else 'FAIL'} - {g.detail}")
    if a.check_gates:
        return 0 if all(g.passed for g in results) else 1
    slot = next((s for s in config["schedule"] if s["slot"] == a.slot), None)
    if slot is None:
        p.error("--final needs --slot, one of " + ", ".join(str(s["slot"]) for s in config["schedule"]))
    out = REPO / "results" / "e2" / "final" / f"slot-{a.slot}"
    if out.exists():
        raise SystemExit(f"{out} already exists; a slot runs once")
    out.mkdir(parents=True)
    gates.write_gates_json(out / "gates.json", results, mode="final")
    gates.require(results)
    extra = {"slot": a.slot, "runs": [r["id"] for r in slot["runs"]], "machine": a.machine}
    doc = slot_manifest(CONFIG, run_id=f"slot-{a.slot}", mode="final", extra=extra)
    manifest.write_json(out / "manifest.json", doc)
    rows = run_slot(config, slot, out)
    return 0 if all(r["replace_reason"] is None for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
