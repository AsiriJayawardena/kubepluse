"""Re-record the tool outputs that the normalisation tests read (experiments/tests/data/samples/outputs/).

    VIRTUAL_ENV= uv run --project core python -m experiments.tests.data.record_samples

Inputs are the synthetic manifests in samples/manifests/ (no evaluation data). Each pinned baseline and
`kubepulse analyze --from-manifests` run on them at target 1.25 (current 1.24), offline, exactly as
experiments/e1/run.py runs them; an empty directory gives the "nothing found" outputs. Absolute paths in
the outputs are replaced by `.` so the recordings carry no machine paths.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
from pathlib import Path

import yaml

from experiments.e1 import baselines as bl

REPO = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent / "samples"
EXE = ".exe" if sys.platform == "win32" else ""
TARGET, CURRENT = "1.25", "1.24"


def _sanitize(text: str, roots: list[Path]) -> str:
    for root in roots:
        for form in {str(root), root.as_posix(), str(root).replace("\\", "\\\\")}:
            text = text.replace(form, ".")
    return re.sub(r"\.[\\/]+\.", ".", text)


def main() -> int:
    cfg = yaml.safe_load((REPO / "experiments" / "e1" / "config.yaml").read_text(encoding="utf-8"))
    out = HERE / "outputs"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        manifests = work / "manifests"
        shutil.copytree(HERE / "manifests", manifests)
        empty = work / "empty"
        empty.mkdir()
        (empty / "empty.yaml").write_text("", encoding="utf-8")
        kubeconfig = work / "empty.kubeconfig"
        env = bl.offline_env(kubeconfig)
        db = REPO / cfg["baselines"]["kubepug"]["database"]
        for tool in ("pluto", "kubent", "kubepug"):
            binary = REPO / f"{cfg['baselines'][tool]['binary']}{EXE}"
            for name, cwd in (("", manifests), ("-empty", empty)):
                files = sorted(p.name for p in cwd.iterdir() if p.suffix == ".yaml")
                argv = {
                    "pluto": bl.pluto_cmd(binary, TARGET),
                    "kubent": bl.kubent_cmd(binary, files, TARGET),
                    "kubepug": bl.kubepug_cmd(binary, ".", TARGET, db),
                }[tool]
                run = bl.run_tool(
                    tool, "manifests", argv, cwd=cwd, env=env, out_dir=work / "out", timeout_s=120
                )
                text = (work / "out" / run.stdout_file).read_text(encoding="utf-8")
                (out / f"{tool}{name}.json").write_text(
                    _sanitize(text, [cwd, work]), encoding="utf-8", newline="\n"
                )
                print(f"{tool}{name}: exit {run.exit_code}")  # noqa: T201
        uv = shutil.which("uv") or "uv"
        report = work / "kubepulse.json"
        argv = bl.kubepulse_manifests_cmd(uv, manifests, TARGET, CURRENT, readiness=True, out=report)
        env = bl.kubepulse_env(
            kubeconfig, source_date_epoch=int(cfg["kubepulse"]["source_date_epoch"]), hash_seed=1
        )
        run = bl.run_tool(
            "kubepulse", "manifests", argv, cwd=REPO / "core", env=env, out_dir=work / "out", timeout_s=300
        )
        doc = json.loads(report.read_text(encoding="utf-8"))
        text = _sanitize(json.dumps(doc, indent=2, sort_keys=True) + "\n", [manifests, work])
        (out / "kubepulse.json").write_text(text, encoding="utf-8", newline="\n")
        print(f"kubepulse: exit {run.exit_code}")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
