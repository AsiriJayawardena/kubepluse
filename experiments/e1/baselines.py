"""Commands for KubePulse and the three baselines, and a runner that never lets a tool reach a cluster.

Each command is built from the pinned binary, the target minor and an input directory; `run_tool` records
argv, cwd, exit code, wall time, stdout and stderr. Every process gets `KUBECONFIG` pointing at an empty
kubeconfig (no clusters, contexts or users) and no in-cluster service variables, so a tool that tried to
contact a cluster would fail instead of reading the user's current context. kubent also gets
`--cluster=false --helm3=false`, its documented switches for the two live collectors.

Exit codes are recorded, not treated as failures: Pluto exits 2/3/4 when it finds deprecated, removed or
replacement-less APIs, and `kubepulse analyze` exits 3 on a high finding. A run is `failed` only when the
process could not start, timed out, or printed no parsable output (see `normalize.parse_json_output`).
"""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

EMPTY_KUBECONFIG = (
    'apiVersion: v1\nkind: Config\nclusters: []\ncontexts: []\nusers: []\ncurrent-context: ""\n'
)
_CLUSTER_ENV = ("KUBECONFIG", "KUBERNETES_SERVICE_HOST", "KUBERNETES_SERVICE_PORT", "KUBERNETES_MASTER")


@dataclass
class ToolRun:
    tool: str
    view: str
    argv: list[str]
    cwd: str
    exit_code: int | None
    wall_s: float
    stdout_file: str
    stderr_file: str
    status: str  # ok | failed | skipped
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def offline_env(kubeconfig: Path, extra: Mapping[str, str] | None = None) -> dict[str, str]:
    """The process environment minus cluster settings, with KUBECONFIG = an empty kubeconfig."""
    if not kubeconfig.is_file():
        kubeconfig.parent.mkdir(parents=True, exist_ok=True)
        kubeconfig.write_text(EMPTY_KUBECONFIG, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in _CLUSTER_ENV}
    env["KUBECONFIG"] = str(kubeconfig)
    env["NO_COLOR"] = "1"
    if extra:
        env.update(extra)
    return env


def kubepulse_env(kubeconfig: Path, *, source_date_epoch: int, hash_seed: int) -> dict[str, str]:
    """offline_env plus reproducibility settings; VIRTUAL_ENV is dropped so uv uses core/.venv."""
    env = offline_env(
        kubeconfig, {"SOURCE_DATE_EPOCH": str(source_date_epoch), "PYTHONHASHSEED": str(hash_seed)}
    )
    env.pop("VIRTUAL_ENV", None)
    return env


def semver_of(minor: str) -> str:
    """`1.25` -> `1.25.0` (the form kubent's --target-version and the others accept)."""
    parts = minor.lstrip("v").split(".")
    while len(parts) < 3:
        parts.append("0")
    return ".".join(parts[:3])


# ---------------------------------------------------------------- commands


# KubePulse runs as AGENTS.md documents it, `cd core && uv run kubepulse analyze ...` (cwd = core/), with
# --frozen so a run never rewrites uv.lock, and VIRTUAL_ENV removed (kubepulse_env).


def kubepulse_snapshot_cmd(uv: str, snapshot: Path, target: str, *, readiness: bool, out: Path) -> list[str]:
    cmd = [uv, "run", "--frozen", "kubepulse", "analyze", "--snapshot", str(snapshot), "--target", target]
    if readiness:
        cmd.append("--include-readiness")
    return [*cmd, "--format", "json", "--out", str(out)]


def kubepulse_manifests_cmd(
    uv: str, manifests: Path, target: str, current: str, *, readiness: bool, out: Path
) -> list[str]:
    cmd = [
        uv,
        "run",
        "--frozen",
        "kubepulse",
        "analyze",
        "--from-manifests",
        str(manifests),
        "--current",
        current,
        "--target",
        target,
    ]
    if readiness:
        cmd.append("--include-readiness")
    return [*cmd, "--format", "json", "--out", str(out)]


def pluto_cmd(binary: Path, target: str) -> list[str]:
    """Run with cwd = the view directory, so `filePath` is relative (Pluto mangles absolute Windows paths)."""
    return [
        str(binary),
        "detect-files",
        "-d",
        ".",
        "--target-versions",
        f"k8s=v{semver_of(target)}",
        "-o",
        "json",
    ]


def kubent_cmd(binary: Path, files: Sequence[str], target: str) -> list[str]:
    cmd = [str(binary), "--cluster=false", "--helm3=false"]
    for f in files:
        cmd += ["-f", f]
    return [*cmd, "--target-version", semver_of(target), "-o", "json"]


def kubepug_cmd(binary: Path, input_path: str, target: str, database: Path) -> list[str]:
    return [
        str(binary),
        "--input-file",
        input_path,
        "--k8s-version",
        f"v{semver_of(target)}",
        "--format",
        "json",
        "--database",
        str(database),
    ]


# ---------------------------------------------------------------- runner


def run_tool(
    tool: str,
    view: str,
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    out_dir: Path,
    timeout_s: float,
    stem: str | None = None,
) -> ToolRun:
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = stem or f"{tool}.{view}"
    stdout_path = out_dir / f"{stem}.stdout"
    stderr_path = out_dir / f"{stem}.stderr"
    start = time.perf_counter()
    try:
        with stdout_path.open("wb") as out, stderr_path.open("wb") as err:
            proc = subprocess.run(  # noqa: S603 - pinned binaries and fixed arguments
                list(argv),
                cwd=str(cwd),
                env=dict(env),
                stdout=out,
                stderr=err,
                timeout=timeout_s,
                check=False,
            )
        code: int | None = proc.returncode
        status, note = "ok", ""
    except subprocess.TimeoutExpired:
        code, status, note = None, "failed", f"timed out after {timeout_s:.0f} s"
    except OSError as exc:
        code, status, note = None, "failed", f"could not start: {exc}"
    wall = time.perf_counter() - start
    return ToolRun(
        tool,
        view,
        list(argv),
        str(cwd),
        code,
        round(wall, 3),
        stdout_path.name,
        stderr_path.name,
        status,
        note,
    )


def skipped(tool: str, view: str, note: str) -> ToolRun:
    return ToolRun(tool, view, [], "", None, 0.0, "", "", "skipped", note)
