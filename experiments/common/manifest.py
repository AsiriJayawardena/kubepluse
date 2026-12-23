"""Run manifests (docs/specs/data-formats.md §7, AGENTS.md rule 10).

`manifest.json` carries the §7 keys (`git_sha`, `git_dirty`, `kb_tag`, `scenario`, `mode`, `profile`,
`kind_version`, `node_image`, `cni`, `tool_versions{}`, `models{}`, `seed`, `written_at`). Experiments add
what they need to be re-run exactly: the sha256 of every external binary (`tool_sha256{}`), every seed
(`seeds{}`), the sha256 of the frozen config and of the PREREG file, and the platform.
"""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from experiments.common.gates import PREREG_REL, git


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def git_state(repo: Path) -> dict[str, Any]:
    sha = git(repo, "rev-parse", "HEAD", check=False).stdout.strip() or None
    status = git(repo, "status", "--porcelain=v1", "--untracked-files=all", check=False).stdout
    return {"git_sha": sha, "git_dirty": bool(status.strip())}


def tool_version(cmd: Sequence[str], *, timeout: float = 60) -> str:
    """First non-empty output line of a version command (stdout, then stderr). Never contacts a cluster."""
    try:
        res = subprocess.run(  # noqa: S603 - fixed tool paths from the config
            list(cmd), capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return f"error: {exc.__class__.__name__}"
    for stream in (res.stdout, res.stderr):
        for line in stream.splitlines():
            if line.strip():
                return line.strip()
    return f"(no output, exit {res.returncode})"


def build_manifest(
    repo: Path,
    *,
    experiment: str,
    run_id: str,
    mode: str,
    kb_tag: str | None,
    tool_versions: Mapping[str, str],
    tool_sha256: Mapping[str, str],
    seeds: Mapping[str, int],
    config_path: Path,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    prereg = repo / PREREG_REL
    manifest: dict[str, Any] = {
        **git_state(repo),
        "kb_tag": kb_tag,
        "scenario": None,  # E1 reads many scenario runs; they are listed under `inputs`
        "mode": mode,
        "profile": None,
        "kind_version": None,
        "node_image": None,
        "cni": None,
        "tool_versions": dict(sorted(tool_versions.items())),
        "models": {},
        "seed": next(iter(seeds.values()), None) if seeds else None,
        "written_at": utc_now(),
        # experiment additions
        "experiment": experiment,
        "run_id": run_id,
        "tool_sha256": dict(sorted(tool_sha256.items())),
        "seeds": dict(sorted(seeds.items())),
        "config": (
            config_path.resolve().relative_to(repo.resolve()).as_posix()
            if config_path.resolve().is_relative_to(repo.resolve())
            else str(config_path)
        ),
        "config_sha256": sha256_file(config_path),
        "prereg_sha256": sha256_file(prereg) if prereg.is_file() else None,
        "platform": {
            "python": sys.version.split()[0],
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
        },
    }
    if extra:
        manifest.update(extra)
    return manifest


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")


def write_jsonl(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
