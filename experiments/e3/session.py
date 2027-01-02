"""One evaluation or development run of E3 on disk: who may start it, and what every program writes about it.

    session = open_session("e3-2027-01-05", "infer")

- An id that starts with `e3-` is the evaluation. Every gate has to pass (experiments/common/gates.py),
  and the frozen `config.yaml` and `cases/` are used. There is no way around the gates.
- An id that starts with `after-` is the test that was added after the results were known (PREREG E3,
  amendment of 2027-01-02, B). It uses `after/config.yaml` and the evaluation cases, and the same gates
  have to pass.
- An id that starts with `dev-` is a development run. It uses `dev/config.yaml` and the development problems
  of `dev/cases/`, never an evaluation case, and needs no gate. Nothing in it is ever scored as a result.

The programs `infer`, `judge` and `live` can be stopped at any time and started again with the same id: what
is there is kept, what is missing is done. Each start adds a line to `sessions.jsonl`. Two copies of one
program never work on the same run (a file lock, which the system gives back when the program ends).
"""

from __future__ import annotations

import json
import os
import platform
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Final

import yaml

from experiments.common import gates, manifest
from experiments.e3.records import CONFIG, load_config

REPO = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
CASES = HERE / "cases"
DEV_CONFIG = HERE / "dev" / "config.yaml"
DEV_CASES = HERE / "dev" / "cases"
OUT = REPO  # below it are results/e3/final and results/e3/dev; tests use another folder
DEV_PREFIX: Final = "dev-"
AFTER_CONFIG = HERE / "after" / "config.yaml"
AFTER_RUNS_REL: Final = "results/e3/after"
AFTER_PREFIX: Final = "after-"
RUN_ID: Final = re.compile(r"[a-z0-9][a-z0-9.-]{2,60}")


class RefusedError(RuntimeError):
    """The run may not start or go on. The message says why, for the person who started it."""


# ---------------------------------------------------------------- the files of one case


@dataclass(frozen=True)
class Case:
    """`case.yaml` and where the rest lies. A development case names an existing scenario, which the judge
    runs, instead of being one itself."""

    id: str
    doc: Mapping[str, Any]
    dir: Path

    @property
    def scenario(self) -> Path:
        """The directory for `scenarios/remediate.sh`."""
        return REPO / self.doc["scenario"] if "scenario" in self.doc else self.dir

    @property
    def snapshot(self) -> Path:
        return (self.dir / self.doc.get("snapshot", "snapshot")).resolve()

    @property
    def target(self) -> str:
        return str(self.doc["versions"]["target"])

    @property
    def minutes(self) -> float:
        """How long its slowest reference run took; an unknown case counts as an average one."""
        return max((float(v) for v in (self.doc.get("minutes") or {}).values()), default=8.0)


def load_case(root: Path, case_id: str) -> Case:
    path = root / case_id / "case.yaml"
    if not path.is_file():
        raise RefusedError(f"{case_id} has no case.yaml ({path})")
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    if doc.get("id") != case_id:
        raise RefusedError(f"{path} is about {doc.get('id')}")
    return Case(case_id, doc, path.parent)


# ---------------------------------------------------------------- the run


@dataclass
class Session:
    run_id: str
    dir: Path
    final: bool
    config: Mapping[str, Any]
    cases_dir: Path
    _lock: IO[str] | None = field(default=None, repr=False)

    def case(self, case_id: str) -> Case:
        return load_case(self.cases_dir, case_id)

    def note(self, program: str, **what: Any) -> None:
        """One line of `sessions.jsonl`: a start, or something that a reader has to know later."""
        line = {"at": manifest.utc_now(), "program": program, **what}
        with (self.dir / "sessions.jsonl").open("a", encoding="utf-8", newline="\n") as file:
            file.write(json.dumps(line, sort_keys=True, ensure_ascii=False) + "\n")

    def close(self) -> None:
        if self._lock is not None:
            self._lock.close()
            self._lock = None

    def __enter__(self) -> Session:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def _lock(path: Path) -> IO[str]:
    """Held until the file is closed or the program ends, however it ends."""
    file = path.open("a", encoding="utf-8")
    try:
        if os.name == "nt":
            import msvcrt

            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        file.close()
        raise RefusedError(f"another copy of this program works on the run ({path.name} is locked)") from None
    return file


def dev_config() -> dict[str, Any]:
    """`config.yaml` with the parts that `dev/config.yaml` replaces."""
    overlay = yaml.safe_load(DEV_CONFIG.read_text(encoding="utf-8"))
    return {**load_config(CONFIG), **overlay}


def after_config() -> dict[str, Any]:
    """`config.yaml` with the one question that the added test asks."""
    added = yaml.safe_load(AFTER_CONFIG.read_text(encoding="utf-8"))
    plan = load_config(CONFIG)
    return {**plan, **added, "modes": {**plan["modes"], **added["modes"]}}


def config_of(run_dir: Path) -> dict[str, Any]:
    """The settings that a run was made with: a development run has its own problems."""
    if run_dir.name.startswith(AFTER_PREFIX):
        return after_config()
    return dev_config() if run_dir.name.startswith(DEV_PREFIX) else load_config(CONFIG)


def open_session(run_id: str, program: str, *, contexts: tuple[str, ...] = (), **note: Any) -> Session:
    """The run `run_id`, new or continued. `contexts` are the clusters that the program will change: each has
    to be a sandbox (AGENTS.md rule 1; the scripts check it again)."""
    if not RUN_ID.fullmatch(run_id):
        raise RefusedError(f"{run_id!r} is no run id: small letters, digits, '.' and '-'")
    results, config_path, mode = [], CONFIG, "final"
    if run_id.startswith(AFTER_PREFIX):
        final, config, cases, root = True, after_config(), CASES, OUT / AFTER_RUNS_REL
        config_path, mode = AFTER_CONFIG, "after"
        results = gates.run_gates(REPO, "E3", mutating=False)  # the one evaluation run stays the only one
    elif run_id.startswith(DEV_PREFIX):
        config_path, mode = DEV_CONFIG, "dev"
        final, config, cases, root = False, dev_config(), DEV_CASES, OUT / gates.E3_DEV_RUNS_REL
        known = {c["id"] for c in load_config(CONFIG)["cases"]}
        if mixed := sorted(known & {c["id"] for c in config["cases"]}):
            raise RefusedError(f"a development run may not use the evaluation cases {mixed}")
    else:
        final, config, cases, root = True, load_config(CONFIG), CASES, OUT / gates.E3_RUNS_REL
        results = gates.run_gates(REPO, "E3", mutating=False, run_id=run_id)
    results += [gates.gate_sandbox_context(REPO, mutating=True, context=c) for c in contexts]
    if failed := [f"{g.name}: {g.detail}" for g in results if not g.passed]:
        raise RefusedError("the gates refuse this run:\n  " + "\n  ".join(failed))

    run_dir = root / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    lock = _lock(run_dir / f"{program}.lock")
    path = run_dir / "manifest.json"
    if not path.is_file():
        doc = manifest.build_manifest(
            REPO,
            experiment="E3",
            run_id=run_id,
            mode=mode,
            kb_tag=config["kb_tag"],
            tool_versions={},  # per start, in sessions.jsonl: the parts can come from several machines
            tool_sha256={},
            seeds={"grading": config["grading"]["seed"], "repeats": config["judging"]["repeat_seed"]},
            config_path=config_path,
            extra={"models": {m["name"]: m["sha256"] for m in config["models"].values()}},
        )
        manifest.write_json(path, doc)
        if final:
            gates.write_gates_json(run_dir / "gates.json", results, mode="final")
    session = Session(run_id, run_dir, final, config, cases, lock)
    state = manifest.git_state(REPO)
    session.note(program, event="start", machine=platform.node(), cpus=os.cpu_count(), **state, **note)
    return session
