"""Scans one fresh kind cluster per input with KubePulse and the two added tools.

    python -m experiments.e1.added.live --run-id added-2027-01-03 --lanes 4 [--only c02]
    python -m experiments.e1.added.live --run-id dev-1 --only empty          # a try-out, never scored

Every tool scans the same cluster twice, one after another, with its default settings. Nothing is changed in
between. KubePulse gets a snapshot of that cluster and the knowledge base of this commit. What is there is
kept, so the program can be started again. An evaluation run needs a clean tree and the amendment in PREREG
E1, committed.

Files, under results/e1/added/<run-id>/<input>/<moment>/: <tool>-1.json and -2.json, runs.json with every
command, exit code and time, and snapshot/.
"""

from __future__ import annotations

import argparse
import os
import queue
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Final

from experiments.common import gates, manifest
from experiments.e1.added.inputs import CONFIG, REPO, RUNS, Input, load_config, load_inputs

SCANS: Final = 2
LIMIT_S: Final = 300


def say(line: str) -> None:
    sys.stdout.write(f"[added {time.strftime('%H:%M:%S', time.gmtime())}] {line}\n")
    sys.stdout.flush()


def commands(
    config: dict[str, Any], item: Input, context: str, kubeconfig: Path, folder: Path, scan: int
) -> dict[str, list[str]]:
    """Output name -> command. kubepreflight refuses a target below its range; then it gets its lowest too."""
    bin_ = REPO / "bin"
    both = ["--kubeconfig", str(kubeconfig), "--context", context]
    pre = [str(bin_ / "kubepreflight"), "scan", *both, "--output", "json", "--serve-report", "never"]
    out: dict[str, list[str]] = {
        f"kubepulse-{scan}": [
            sys.executable, "-m", "kubepulse.cli", "analyze", "--snapshot", str(folder / "snapshot"),
            "--kb", str(REPO / "kb"), "--target", item.target, "--include-readiness",
            "--format", "json", "--out", str(folder / f"kubepulse-{scan}.json"),
        ],
        f"kube-upgrade-check-{scan}": [
            str(bin_ / "kube-upgrade-check"), *both, "--target", item.target, "-o", "json", "--no-eol",
        ],
    }  # fmt: skip
    lowest = config["tools"]["kubepreflight"]["lowest_target"]
    below = tuple(map(int, item.target.split("."))) < tuple(map(int, lowest.split(".")))
    targets = {"kubepreflight": item.target} | ({"kubepreflight-lowest": lowest} if below else {})
    for name, target in targets.items():
        file = folder / f"{name}-{scan}.json"
        out[f"{name}-{scan}"] = [
            *pre, "--target-version", target, "--output-dir", str(folder), "--findings-out", str(file),
        ]  # fmt: skip
    return out


class Lane:
    def __init__(self, number: int, run_dir: Path, config: dict[str, Any]) -> None:
        self.number, self.run_dir, self.config = number, run_dir, config

    def names(self, item: Input) -> list[str]:
        return [f"kubepulse-{p}-fix{self.number}" for p in item.profiles]

    def script(self, path: Path, *args: str, log: Path, env: dict[str, str]) -> None:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as file:
            done = subprocess.run(  # noqa: S603 - our own scripts
                [shutil.which("bash") or "bash", path.as_posix(), *args],
                cwd=REPO, env=env, stdin=subprocess.DEVNULL, stdout=file, stderr=subprocess.STDOUT,
                timeout=2400, check=False,
            )  # fmt: skip
        if done.returncode != 0:
            raise RuntimeError(f"{path.name} ended with {done.returncode} ({log})")

    def one(self, item: Input) -> None:
        cluster = self.names(item)[0]
        context = f"kind-{cluster}"
        for name in self.names(item):
            gates.require([gates.gate_sandbox_context(REPO, mutating=True, context=f"kind-{name}")])
        folder, own = self.run_dir / item.id, REPO / ".cache" / "e1-added" / f"lane{self.number}"
        shutil.rmtree(folder, ignore_errors=True)
        shutil.rmtree(own, ignore_errors=True)
        own.mkdir(parents=True, mode=0o700)
        env = {
            **os.environ,
            "KP_CLUSTER_SUFFIX": f"fix{self.number}",
            "KUBECONFIG": str(own / "kubeconfig"),
            "KP_RUN_DIR": folder.as_posix(),
            "KP_MODE": item.mode,
            "KP_WITHOUT_KUBEPULSE": "1",
        }
        log = folder / "logs"
        try:
            if item.dir is None:
                self.script(REPO / "testbed/up.sh", item.profiles[0], log=log / "setup.log", env=env)
            else:
                self.script(item.dir / "setup.sh", log=log / "setup.log", env=env)
            for moment in item.moments:
                if moment == "control" and item.dir is not None:
                    self.script(item.dir / "control.sh", log=log / "control.log", env=env)
                self.scan(item, folder / moment, context, cluster, env)
            manifest.write_json(folder / "done.json", {"input": item.id, "at": manifest.utc_now()})
        finally:
            for profile in item.profiles:
                self.script(REPO / "testbed/down.sh", profile, log=log / "down.log", env=env)
            shutil.rmtree(own, ignore_errors=True)

    def scan(self, item: Input, folder: Path, context: str, cluster: str, env: dict[str, str]) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        taken = [sys.executable, str(REPO / "testbed/snapshot.py"), "--context", context]
        taken += ["--kind-cluster", cluster, "--out", str(folder / "snapshot")]
        runs = [self.run("snapshot", taken, folder, env)]
        if runs[0]["exit"] != 0:
            raise RuntimeError(f"{item.id}: no snapshot ({folder}/snapshot.err)")
        for number in range(1, SCANS + 1):
            wanted = commands(self.config, item, context, Path(env["KUBECONFIG"]), folder, number)
            runs += [self.run(name, command, folder, env) for name, command in wanted.items()]
        manifest.write_json(folder / "runs.json", runs)

    @staticmethod
    def run(name: str, command: Sequence[str], folder: Path, env: dict[str, str]) -> dict[str, Any]:
        """One command. What it prints goes into <name>.out, or into the JSON file if the tool writes none."""
        began = time.monotonic()
        done = subprocess.run(  # noqa: S603 - pinned programs, arguments without a shell
            list(command), env=env, cwd=folder, capture_output=True, text=True, encoding="utf-8",
            timeout=LIMIT_S, check=False,
        )  # fmt: skip
        if name.startswith("kube-upgrade-check"):
            (folder / f"{name}.json").write_text(done.stdout, encoding="utf-8")
        else:
            (folder / f"{name}.out").write_text(done.stdout, encoding="utf-8")
        (folder / f"{name}.err").write_text(done.stderr, encoding="utf-8")
        shown = [str(c).replace(str(REPO), ".") for c in command]
        took = round(time.monotonic() - began, 2)
        return {"name": name, "command": shown, "exit": done.returncode, "s": took}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E1, added comparison: scan the clusters")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--lanes", type=int, default=1, choices=range(1, 7), metavar="1..6")
    parser.add_argument("--only", action="append", default=[])
    args = parser.parse_args(argv)
    config = load_config()
    final = not args.run_id.startswith("dev-")
    if final:
        prereg = gates.gate_prereg_committed(REPO, "E1")
        checks = [gates.gate_clean_tree(REPO), prereg, gates.gate_kb_tag(REPO, config["kb_tag"])]
        plan = gates.prereg_section((REPO / gates.PREREG_REL).read_text(encoding="utf-8"), "E1") or ""
        failed = [c.detail for c in checks if not c.passed]
        if CONFIG.parent.relative_to(REPO).as_posix() not in plan:
            failed.append("PREREG E1 does not name this comparison")
        if failed:
            sys.stderr.write("added: refused: " + "; ".join(failed) + "\n")
            return 2
        if not args.run_id.startswith(config["run_prefix"]):
            sys.stderr.write(f"added: an evaluation run id starts with {config['run_prefix']}\n")
            return 2
    run_dir = RUNS / args.run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    if not (run_dir / "manifest.json").is_file():
        manifest.write_json(
            run_dir / "manifest.json",
            manifest.build_manifest(
                REPO, experiment="E1", run_id=args.run_id, mode="added" if final else "dev",
                kb_tag=config["kb_tag"],
                tool_versions={k: v["version"] for k, v in config["tools"].items()},
                tool_sha256={k: v["sha256"] for k, v in config["tools"].items()},
                seeds={}, config_path=CONFIG, extra={},
            ),
        )  # fmt: skip
    wanted = [i for i in load_inputs(config) if not args.only or i.id in args.only]
    waiting: queue.Queue[Input] = queue.Queue()
    for item in wanted:
        if not (run_dir / item.id / "done.json").is_file():
            waiting.put(item)
    say(f"{waiting.qsize()} of {len(wanted)} inputs to scan, {args.lanes} lanes")
    failed_ids: list[str] = []

    def work(number: int) -> None:
        lane = Lane(number, run_dir, config)
        while True:
            try:
                item = waiting.get_nowait()
            except queue.Empty:
                return
            began = time.monotonic()
            try:
                lane.one(item)
                say(f"{item.id}: scanned in {(time.monotonic() - began) / 60:.1f} min, lane {number}")
            except Exception as error:  # noqa: BLE001 - the others go on; start it again for this one
                failed_ids.append(item.id)
                say(f"{item.id}: FAILED: {error}")

    threads = [threading.Thread(target=work, args=(n,)) for n in range(1, args.lanes + 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    say(f"end; missing: {', '.join(failed_ids) or 'none'}")
    return 3 if failed_ids else 0


if __name__ == "__main__":
    sys.exit(main())
