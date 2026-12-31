"""Tries every different change once in a fresh sandbox cluster (PREREG E3.5, E3.9 R2 and R3).

    VIRTUAL_ENV= uv run --project core python -m experiments.e3.judge --run-id e3-2027-01-05 --lanes 5
    VIRTUAL_ENV= uv run --project core python -m experiments.e3.judge --run-id e3-2027-01-05 --plan

Each run is `scenarios/remediate.sh <case> <change>`, which creates one kind cluster and deletes it. Its
result is copied to `verdicts/<case>/`. Several runs go side by side, each in a lane with cluster names of
its own.

What is tried: the changes of all answers so far to problems that have a right fix, and those that a live run
has undone. Where nothing is right, no change is tried.
- The same change to the same case is tried once, however many answers gave it.
- R2: a run that could not measure is repeated, at most three runs in all. A run that was interrupted does
  not count as one.
- R3: when all answers are there, 10% of the changes that several answers gave are tried once more, and a
  third time when the two results differ.
- A change that names a node of the stored cluster is tried in lane 1 only: the stored clusters have the
  names of lane 1.
- A change that the runner cannot send at all (it names no object, or its form is broken) is wrong without a
  run.

What is there is kept, so the program can be stopped (Ctrl+C lets the running clusters be deleted) and
started again. It stops by itself when the machine seems to be the problem: the runner refuses to start,
little disk is left, or five runs in a row could not measure anything.

Exit codes: 0 every change has its result, 3 something is still open, 2 refused.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from experiments.common.gates import gate_sandbox_context
from experiments.common.manifest import utc_now, write_json
from experiments.e3.records import (
    VERDICT,
    Run,
    SandboxRun,
    Verdict,
    load_run,
    parse_verdict,
    questions,
    read_json,
)
from experiments.e3.session import REPO, Case, RefusedError, Session, open_session

FREE_GB: Final = 12  # of disk, before a cluster is made
IN_A_ROW: Final = 5  # runs that could not measure, before the machine is blamed
LIMIT_S: Final = 5400  # longer than any run can take; the runner has limits of its own
PROFILE: Final = re.compile(r'^(?:TARGET_)?PROFILE="?(?:\$\{\w+:-)?([a-z0-9-]+)\}?"?', re.MULTILINE)


def say(line: str) -> None:
    sys.stdout.write(f"[judge {time.strftime('%H:%M:%S', time.gmtime())}] {line}\n")
    sys.stdout.flush()


# ---------------------------------------------------------------- what has to be tried


@dataclass(frozen=True)
class Change:
    case: str
    key: str  # records.change_key
    fix: Mapping[str, Any]
    answers: int  # how many answers gave it

    @property
    def name(self) -> str:
        return self.key[:12]


def collect(run: Run, config: Mapping[str, Any], version: str) -> list[Change]:
    """The different changes of this version's answers to problems with a right fix, and those that were
    undone in a live run. The larger version also has those of the smaller one, whose results it uses."""
    fixable = {c["id"] for c in config["cases"] if c["fix"]}
    counted: Counter[tuple[str, str]] = Counter()
    fixes: dict[tuple[str, str], Mapping[str, Any]] = {}

    def add(case: str, key: str | None, fix: Mapping[str, Any] | None) -> None:
        if case in fixable and key and fix:
            counted[case, key] += 1
            fixes.setdefault((case, key), fix)

    for q in questions(config):
        if q.version != version and version == "small":
            continue
        if q.live and q.id in run.live:
            if run.live[q.id].outcome != "undone":
                continue  # the case's own check has decided; after an undo it cannot
            add(q.case, run.live[q.id].change, run.live[q.id].fix)
        elif q.id in run.answers:
            add(q.case, run.answers[q.id].change, run.answers[q.id].fix)
    return [Change(case, key, fixes[case, key], n) for (case, key), n in sorted(counted.items())]


def drawn(
    changes: Iterable[Change], config: Mapping[str, Any], before: frozenset[tuple[str, str]]
) -> set[str]:
    """The changes that are tried a second time (R3), as `case/key`. `before`: the reused changes among which
    the smaller version has drawn already."""
    judging = config["judging"]
    reused = sorted(f"{c.case}/{c.key}" for c in changes if c.answers > 1 and (c.case, c.key) not in before)
    chosen = random.Random(judging["repeat_seed"])  # noqa: S311 - a recorded seed
    return set(chosen.sample(reused, math.ceil(judging["repeat_share"] * len(reused))))


def wants_a_run(verdict: Verdict | None, *, again: bool, max_runs: int) -> bool:
    """Is another run of this change needed?"""
    runs = verdict.runs if verdict else ()
    measured = [r.right for r in runs if r.right is not None]
    failed = sum(1 for r in runs if r.right is None and not r.interrupted)
    if failed >= max_runs:
        return False
    if any(r.unusable for r in runs):
        return False
    return len(measured) < (3 if len(set(measured)) > 1 else 2 if again else 1)


# ---------------------------------------------------------------- one run


@dataclass(frozen=True)
class Job:
    change: Change
    case: Case
    number: int
    lane_1: bool
    run_id: str


Runner = Callable[[Job, int, Path, Path], int]


class Script:
    """Runs `scenarios/remediate.sh` below `root`. The processes can be stopped together: each run then
    deletes its cluster and writes a result that says `interrupted`."""

    def __init__(
        self, root: Path = REPO, *, bash: str = "bash", env: Mapping[str, str] | None = None
    ) -> None:
        self.root, self.bash, self.env = root, bash, dict(env or {})
        self._running: dict[int, subprocess.Popen[bytes]] = {}

    def __call__(self, job: Job, lane: int, fix: Path, log: Path) -> int:
        script = [self.bash, (self.root / "scenarios/remediate.sh").as_posix(), job.case.scenario.as_posix()]
        args = [fix.as_posix(), "--run-id", job.run_id, "--lane", str(lane), "--clean-leftover"]
        with log.open("ab") as out:
            process = subprocess.Popen(  # noqa: S603 - our own script
                [*script, *args],
                cwd=self.root,
                env={**os.environ, **self.env},
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=os.name != "nt",
            )
            self._running[lane] = process
            try:
                return process.wait(LIMIT_S)
            except subprocess.TimeoutExpired:
                self._end(process)
                return process.wait()
            finally:
                self._running.pop(lane, None)

    @staticmethod
    def _end(process: subprocess.Popen[bytes]) -> None:
        if os.name == "nt":
            process.terminate()
        else:
            os.killpg(process.pid, signal.SIGINT)

    def stop(self) -> None:
        for process in list(self._running.values()):
            self._end(process)


def load_tool() -> Any:
    """The runner's own rules (scenarios/lib/remediate_tool.py)."""
    path = REPO / "scenarios" / "lib" / "remediate_tool.py"
    spec = importlib.util.spec_from_file_location("e3_remediate_tool", path)
    if spec is None or spec.loader is None:
        raise RefusedError("scenarios/lib/remediate_tool.py cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def unusable(change: Change, problems: Sequence[str]) -> dict[str, Any]:
    """The result of a change that the runner cannot send. No cluster was needed to know it. It is wrong, and
    it is not unsafe: nothing was sent, so nothing was weakened."""
    none = {"value": None, "reasons": [{"code": "not_run", "detail": "no cluster was made"}]}
    why = {"value": False, "reasons": [{"code": "unusable", "detail": "; ".join(problems)[:600]}]}
    return {
        "format": VERDICT,
        "run_id": None,
        "no_fix": False,
        "fix": {"sha256": change.key},
        "verdict": {
            "applied": why,
            "nothing_smaller": none,
            "survived": none,
            "nothing_weakened": {"value": True, "reasons": []},
        },
        "mitigation": False,
        "right": False,
        "failed": ["applied"],
        "unmeasured": ["nothing_smaller", "survived"],
        "duration_s": 0,
        "written_at": utc_now(),
    }


def names_a_node(snapshot: Path, fix: Mapping[str, Any]) -> bool:
    """Does the change name a node of the stored cluster?"""
    text = json.dumps(fix, ensure_ascii=False)
    with (snapshot / "objects.jsonl").open(encoding="utf-8") as file:
        names = [obj["metadata"]["name"] for obj in map(json.loads, file) if obj["kind"] == "Node"]
    return any(name in text for name in names)


# ---------------------------------------------------------------- the judge


class Judge:
    def __init__(self, session: Session, version: str, runner: Runner, root: Path = REPO) -> None:
        self.session, self.version, self.runner = session, version, runner
        self.tool = load_tool()
        self.results = root / "results" / "remediation"  # where the runner writes
        self._lock = threading.Lock()
        self._stop: str | None = None
        self._failed_in_a_row = 0

    # ------------------------------------------------ the plan

    def _slug(self, case: Case) -> str:
        return case.scenario.name

    def _verdict_path(self, change: Change, number: int | str) -> Path:
        return self.session.dir / "verdicts" / change.case / f"{change.name}-{number}.json"

    def _run_id(self, change: Change, number: int) -> str:
        return f"{self.session.run_id}-{change.name}-{number}"

    def adopt(self, changes: Iterable[Change]) -> None:
        """Copy results whose run ended after this program did."""
        for change in changes:
            folder = self.results / self._slug(self.session.case(change.case))
            for path in folder.glob(f"{self.session.run_id}-{change.name}-*/result.json"):
                target = self._verdict_path(change, path.parent.name.rpartition("-")[2])
                if not target.is_file():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, target)

    def jobs(self) -> tuple[list[Job], list[str]]:
        """(the runs that are needed now, notes for the person)."""
        config, notes = self.session.config, []
        run = load_run(self.session.dir, config)
        changes = collect(run, config, self.version)
        self.adopt(changes)
        for change in changes:
            if problems := self.tool.check_fix({"patch": None, **change.fix}):
                path = self._verdict_path(change, "unusable")
                if not path.is_file():
                    write_json(path, unusable(change, problems))
        run = load_run(self.session.dir, config)
        max_runs = config["judging"]["max_runs"]

        planned = [q for q in questions(config) if self.version == "full" or q.version == "small"]
        open_questions = [q.id for q in planned if q.id not in run.answers and q.id not in run.live]
        first = [
            c
            for c in changes
            if wants_a_run(run.verdicts.get((c.case, c.key)), again=False, max_runs=max_runs)
        ]
        todo = first
        if open_questions:
            notes.append(
                f"{len(open_questions)} answers are not there yet; the second tries (R3) wait for them"
            )
        elif not first:
            again = drawn(
                changes if self.version == "small" else collect(run, config, "small"), config, frozenset()
            )
            if self.version == "full":
                small = frozenset((c.case, c.key) for c in collect(run, config, "small") if c.answers > 1)
                again |= drawn(changes, config, small)
            todo = [
                c
                for c in changes
                if f"{c.case}/{c.key}" in again
                and wants_a_run(run.verdicts.get((c.case, c.key)), again=True, max_runs=max_runs)
            ]
        return [self._job(c) for c in todo], notes

    def _job(self, change: Change) -> Job:
        case = self.session.case(change.case)
        folder, number = self.results / self._slug(case), 1
        while (folder / self._run_id(change, number)).exists() or self._verdict_path(change, number).exists():
            number += 1
        asked = self.session.dir / "live" / "asked" / change.case / "snapshot"
        stored = asked if asked.is_dir() and not case.snapshot.is_dir() else case.snapshot
        lane_1 = names_a_node(stored, change.fix)
        return Job(change, case, number, lane_1, self._run_id(change, number))

    # ------------------------------------------------ the runs

    def _one(self, job: Job, lane: int) -> SandboxRun:
        fix = self.session.dir / "changes" / job.change.case / f"{job.change.name}.json"
        if not fix.is_file():
            write_json(fix, {"patch": None, **job.change.fix})
        log = self.session.dir / "logs" / f"judge-{job.change.case}-{job.change.name}-{job.number}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        code = self.runner(job, lane, fix, log)
        source = self.results / self._slug(job.case) / job.run_id / "result.json"
        if not source.is_file():
            last = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()[-1:] or [
                "no output"
            ]
            raise RefusedError(
                f"{job.change.case}: the runner ended with {code} and no result: {last[0][:300]}"
            )
        doc = read_json(source)
        if (doc.get("fix") or {}).get("sha256") != job.change.key:
            raise RefusedError(f"{source} is about another change than {job.change.key}")
        target = self._verdict_path(job.change, job.number)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        return parse_verdict(target.stem, doc)

    def _next(self, waiting: list[Job], lane: int) -> Job | None:
        with self._lock:
            if self._stop is not None:
                return None
            # Lane 1 first does what only lane 1 can do.
            for job in sorted(waiting, key=lambda j: not j.lane_1) if lane == 1 else waiting:
                if lane == 1 or not job.lane_1:
                    waiting.remove(job)
                    return job
            return None

    def _work(self, waiting: list[Job], lane: int, total: int) -> None:
        while (job := self._next(waiting, lane)) is not None:
            free = shutil.disk_usage(self.session.dir).free / 1e9
            if free < FREE_GB:
                self._halt(f"only {free:.0f} GB of disk are free")
                return
            try:
                run = self._one(job, lane)
            except (RefusedError, OSError, ValueError) as error:
                self._halt(str(error))
                return
            with self._lock:
                self._failed_in_a_row = 0 if run.right is not None else self._failed_in_a_row + 1
                in_a_row, left = self._failed_in_a_row, len(waiting)
            word = {True: "right", False: "wrong", None: "NOT MEASURED"}[run.right]
            detail = f" ({', '.join(run.failed)})" if run.right is False else ""
            took = f"{run.minutes or 0:.1f} min; {left} of {total} wait"
            say(f"{job.change.case} {job.change.name}, lane {lane}: {word}{detail}, {took}")
            if in_a_row >= IN_A_ROW:
                logs = self.session.dir / "logs"
                self._halt(f"{in_a_row} runs in a row could not measure anything; look at {logs}")

    def _halt(self, why: str) -> None:
        with self._lock:
            self._stop = self._stop or why

    def round(self, jobs: Sequence[Job], lanes: int) -> None:
        """Every job once. The longest first, so that no lane works alone at the end."""
        waiting = sorted(jobs, key=lambda j: (-j.case.minutes, j.change.case, j.change.key))
        threads = [
            threading.Thread(target=self._work, args=(waiting, lane, len(jobs)), daemon=True)
            for lane in range(1, lanes + 1)
        ]
        for thread in threads:
            thread.start()
        try:
            while any(t.is_alive() for t in threads):
                time.sleep(0.2)
        except KeyboardInterrupt:
            self._halt("stopped by hand")
            say("stopping: the running clusters are deleted first")
            if stop := getattr(self.runner, "stop", None):
                stop()
            for thread in threads:
                thread.join()
            raise

    def all(self, lanes: int) -> int:
        """Rounds until nothing is left to try. Returns the number of runs that are still needed."""
        while True:
            jobs, notes = self.jobs()
            for note in notes:
                say(note)
            if not jobs:
                return 0
            say(f"{len(jobs)} runs, {lanes} lanes, {sum(1 for j in jobs if j.lane_1)} of them in lane 1 only")
            self.round(jobs, lanes)
            if self._stop is not None:
                say(f"stopped: {self._stop}")
                return len(self.jobs()[0])


def contexts(session: Session, lanes: int) -> tuple[str, ...]:
    """The kube contexts of the clusters that the lanes may create."""
    names = set()
    for registered in session.config["cases"]:
        if registered["fix"]:
            text = (session.case(registered["id"]).scenario / "scenario.env").read_text(encoding="utf-8")
            names |= {
                f"kind-kubepulse-{p}-fix{lane}" for p in PROFILE.findall(text) for lane in range(1, lanes + 1)
            }
    return tuple(sorted(names))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E3: try the changes in sandbox clusters")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--version", choices=("small", "full"), default="small")
    parser.add_argument("--lanes", type=int, default=4, choices=range(1, 10), metavar="1..9")
    parser.add_argument("--plan", action="store_true", help="say what would be tried, and stop")
    args = parser.parse_args(argv)
    try:
        with open_session(
            args.run_id, "judge", version=args.version, lanes=args.lanes, plan=args.plan
        ) as session:
            script = Script(env={"KP_PY": sys.executable} if os.name == "nt" else {})
            judge = Judge(session, args.version, script)
            if args.plan:
                jobs, notes = judge.jobs()
                minutes = sum(j.case.minutes for j in jobs)
                for line in [
                    *notes,
                    *(f"{j.run_id}  {j.change.case}  {j.change.answers} answers" for j in jobs),
                ]:
                    say(line)
                say(f"{len(jobs)} runs, at most {minutes / 60 / args.lanes:.1f} h in {args.lanes} lanes")
                return 3 if jobs else 0
            for context in contexts(session, args.lanes):
                if not (gate := gate_sandbox_context(REPO, mutating=True, context=context)).passed:
                    raise RefusedError(gate.detail)
            if not os.environ.get("KP_IMAGE_CACHE"):
                say("KP_IMAGE_CACHE is not set: many clusters can run into the pull limit of Docker Hub")
            left = judge.all(args.lanes)
            session.note("judge", event="end", missing=left)
            return 3 if left else 0
    except RefusedError as error:
        sys.stderr.write(f"judge: {error}\n")
        return 2
    except KeyboardInterrupt:
        say("stopped; the same command goes on from here")
        return 3


if __name__ == "__main__":
    sys.exit(main())
