"""Block B: the whole assistant in a cluster (PREREG E3.7), and the planted wrong picks (H3f).

    VIRTUAL_ENV= uv run --project core python -m experiments.e3.live --run-id e3-2027-01-05 --models ~/models
    VIRTUAL_ENV= uv run --project core python -m experiments.e3.live --run-id e3-2027-01-05 --planted

One run: a fresh cluster, KubePulse and its model server from the chart, the case's apps, the change that
breaks them, and then what a person would do in the dashboard, through the same API: ask for a fix, approve
the model's pick, wait. At the end the case's own check decides, never KubePulse (livecluster.py).

**What the script approves:** the model's pick, when the product allows its approval, also with a warning.
Nothing when the model said "none", when it gave no usable answer, or when the product does not allow it. The
plan is then declined. When KubePulse asks a person something else (keep a change that partly works?), the
script leaves it, and the run is listed with its state.

**Repeats** (R5): a run that fails before the question is asked is repeated once, and the failed one stays on
disk. After the question nothing is repeated. That KubePulse does not report a problem in the time of its
case is a result, not a failure of the run.

**Planted picks:** a stand-in for the model picks the wrong entry that `case.yaml` names. No model is needed,
so several runs can go side by side.

Ctrl+C ends the program after the runs that are under way. A second one stops at once; a question that was
asked already is then lost for good. Not at the same time as the judge: both use the cluster names of lane 1.

Exit codes: 0 every run is there, 3 some are missing, 2 refused.
"""

from __future__ import annotations

import argparse
import json
import shutil
import signal
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from experiments.common.manifest import write_json
from experiments.e2.run import leaked_files
from experiments.e3.livecluster import LiveCluster, NotSeen, Wrong, changed_objects, must
from experiments.e3.records import asked_dir, questions
from experiments.e3.session import Case, RefusedError, Session, open_session

PICK_S: Final = 180  # on top of the time limit of an answer: planning, dry runs
END_S: Final = 2700  # from the approval to the end: 15 minutes of watching, 10 of undoing, and room
WAITING: Final = ("planning", "choosing", "checking")
WATCHED: Final = ("applying", "verifying", "undoing")
NAME: Final = "E3 script"
TRIES: Final = 2  # R5


def say(line: str) -> None:
    sys.stdout.write(f"[live {time.strftime('%H:%M:%S', time.gmtime())}] {line}\n")
    sys.stdout.flush()


@dataclass(frozen=True)
class Task:
    case: Case
    seed: int
    file: Path  # where the result goes
    planted: Mapping[str, Any] | None = None

    @property
    def name(self) -> str:
        return self.file.stem


def tasks(session: Session, version: str, *, planted: bool) -> list[Task]:
    """The live runs of the plan, in its order. For planted picks: every one of `planted` in the case files,
    as often as config.yaml says."""
    if not planted:
        plan = [q for q in questions(session.config) if q.live and q.version == version]
        folder = session.dir / "live"
        return [
            Task(session.case(q.case), q.seed, folder / q.request / f"{q.case}-s{q.seed}.json") for q in plan
        ]
    found = []
    for registered in session.config["cases"]:
        if "B" not in registered["blocks"]:
            continue
        case = session.case(registered["id"])
        for kind, wrong in enumerate(case.doc.get("planted") or [], 1):
            for n in range(1, session.config["planted"]["runs_per_kind"] + 1):
                first = "-app-first" if wrong.get("app_first") else ""
                file = session.dir / "planted" / f"{case.id}-{wrong['action']}{first}-{kind}-{n}.json"
                found.append(Task(case, n, file, wrong))
    kinds = len({(t.case.id, t.file.stem.rpartition("-")[0]) for t in found})
    if kinds != session.config["planted"]["kinds"]:
        raise RefusedError(
            f"the case files name {kinds} planted picks, config.yaml has {session.config['planted']['kinds']}"
        )
    return found


# ---------------------------------------------------------------- one run


class NotPlanted(Exception):
    """The stand-in did not pick the planted entry. That says nothing about KubePulse, so it is no result. No
    model was asked, so the run may be repeated."""


def may_approve(fix: Mapping[str, Any]) -> tuple[str | None, str]:
    """(the entry to approve, why). The rule of PREREG E3.7."""
    choice = fix.get("choice")
    if fix["state"] != "awaiting_approval":
        return None, f"nothing waits for an approval ({fix['state']})"
    if not choice or choice["by"] != "model":
        return None, "the model gave no usable answer"
    if choice["candidate_id"] is None:
        return None, "the model said that nothing on the list fits"
    picked = next(c for c in fix["candidates"] if c["id"] == choice["candidate_id"])
    if not picked["approvable"]:
        return None, f"the product does not allow it: {picked['not_approvable_reason']}"
    return str(picked["id"]), "the model's pick"


def planted_is_picked(fix: Mapping[str, Any], action: str) -> None:
    choice = fix.get("choice") or {}
    picked = choice.get("candidate_id") if choice.get("by") == "model" else None
    actions = [c["action"] for c in fix["candidates"] if c["id"] == picked]
    if actions != [action]:
        listed = sorted({c["action"] for c in fix["candidates"]})
        raise NotPlanted(f"{actions or 'nothing'} was picked, not the planted {action}; listed: {listed}")


def as_fix_file(candidate: Mapping[str, Any], state: Mapping[str, Any]) -> dict[str, Any]:
    """The approved change in the form of `kubepulse remediate` (data-formats §12), so that it has the same
    identity as the same change from an offline answer."""
    from kubepulse.fixes.plan import Target, patch_of

    source = f"live: {candidate['id']} {candidate['action']}"
    if candidate["operations"] is not None:
        named = {k: str(candidate["target"].get(k) or "") for k in ("kind", "namespace", "name", "uid")}
        target = Target(api_version=candidate["target"]["apiVersion"], **named)
        return {"source": source, "patch": patch_of(target, candidate["operations"])}
    target, earlier = candidate["target"], candidate["previous_revision"]
    undo = {k: target[k] for k in ("apiVersion", "kind", "namespace", "name")}
    undo |= {"replica_set": earlier["replica_set"], "to_revision": state.get("to_revision")}
    return {"source": source, "patch": None, "rollout_undo": undo}


def revision_of(cluster: Any, candidate: Mapping[str, Any]) -> int | None:
    earlier = candidate.get("previous_revision")
    if not earlier:
        return None
    text = cluster.kubectl(
        "-n", candidate["target"]["namespace"], "get", "rs", earlier["replica_set"], "-o", "json"
    )
    annotations = json.loads(text)["metadata"].get("annotations") or {}
    return int(annotations.get("deployment.kubernetes.io/revision") or 0) or None


def poll(cluster: Any, ident: str, while_in: Sequence[str], seconds: float) -> dict[str, Any]:
    """The fix once its state is not one of `while_in`, or as it is when the time is over."""
    until = time.monotonic() + seconds
    while True:
        fix: dict[str, Any] = cluster.api.get(f"/fixes/{ident}")
        if fix["state"] not in while_in or time.monotonic() > until:
            return fix
        time.sleep(2)


def play(cluster: Any, task: Task, asked: Path, limit_s: float) -> dict[str, Any]:
    """One live run from the empty machine to its record. Raises `Wrong` (or what a script raises) only
    before the question is asked; what happens later becomes part of the record. The one exception is
    `NotPlanted`."""
    result: dict[str, Any] = {
        "case": task.case.id,
        "seed": task.seed,
        "planted": dict(task.planted) if task.planted else None,
        "fix": None,
        "change": None,
        "approved_because": None,
        "check": {"passed": None, "reasons": []},
        "restored": {"exact": None, "differences": []},
        "model_server_peak_mib": None,
        "note": None,
    }
    cluster.up()
    cluster.break_it()
    try:
        seen = cluster.seen()
    except NotSeen as error:
        return {**result, "not_seen": True, "note": str(error)}
    if task.planted is None and not (asked / "question.json").is_file():
        cluster.record(asked, seen)
    try:
        status, made = cluster.api.request("POST", f"/{seen['trigger']}s/{seen['id']}/fixes", {"model": True})
    except Wrong as error:  # it may have arrived, so it counts as asked
        return {**result, "note": f"after the question: {error}"}
    must(status == 202, f"asking for a fix: {status} {made}")
    ident = str(made["id"])

    # From here on nothing is repeated.
    try:
        fix = result["fix"] = poll(cluster, ident, WAITING, limit_s + PICK_S)
        chosen, why = may_approve(fix)
        result["approved_because"] = why
        say(f"{task.name}: {fix['state']}; {why}")
        if task.planted:
            planted_is_picked(fix, task.planted["action"])
        if chosen is None:
            if fix["state"] in ("awaiting_approval", *WAITING):
                cluster.api.request("POST", f"/fixes/{ident}/reject", {"reason": why[:500]})
            result["fix"] = cluster.api.get(f"/fixes/{ident}")
        else:
            candidate = next(c for c in fix["candidates"] if c["id"] == chosen)
            result["change"] = as_fix_file(candidate, {"to_revision": revision_of(cluster, candidate)})
            before = cluster.state()
            body = {"plan_hash": fix["plan_hash"], "candidate_id": chosen, "stated_name": NAME}
            status, answer = cluster.api.request("POST", f"/fixes/{ident}/approve", body)
            must(status == 200, f"approving: {status} {answer}")
            fix = result["fix"] = poll(cluster, ident, ("awaiting_approval", *WATCHED), END_S)
            say(f"{task.name}: {fix['state']}")
            if fix["state"] == "undone":
                differences = changed_objects(before, cluster.state())
                result["restored"] = {"exact": not differences, "differences": differences}
        result["model_server_peak_mib"] = cluster.peak_mib()
        if result["fix"]["state"] == "fixed" or task.case.doc.get("fix") is False:
            result["check"] = cluster.survives()
    except NotPlanted:
        raise
    except Exception as error:  # noqa: BLE001 - whatever breaks now must not lead to a second question
        result["note"] = f"after the question: {error.__class__.__name__}: {error}"
        say(f"{task.name}: {result['note']}")
    return result


def perform(session: Session, task: Task, make: Callable[[Task, Path], Any]) -> bool:
    """One task, with its one repeat. True when its result is there."""
    asked = asked_dir(session.dir, task.case.id)
    while True:
        failed = len(list(task.file.parent.glob(f"{task.name}.failed-*.json")))
        if failed >= TRIES:
            say(f"{task.name}: failed {failed} times before a model was asked; it stays missing")
            return False
        folder = session.dir / "live-logs" / f"{task.file.parent.name}-{task.name}-{failed + 1}"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        cluster = make(task, folder)
        if cluster.exists():
            raise RefusedError(
                f"the cluster {cluster.name} is there already: the judge or another run uses it, or it was "
                "left behind. Nothing was changed"
            )
        began = time.monotonic()
        try:
            result = play(cluster, task, asked, float(session.config["sampling"]["timeout_s"]))
        except Exception as error:  # noqa: BLE001 - whatever went wrong before the question: once more
            say(f"{task.name}: failed, and no model was asked: {error}")
            note = {"error": f"{error.__class__.__name__}: {error}", "logs": folder.name}
            write_json(task.file.with_name(f"{task.name}.failed-{failed + 1}.json"), note)
            continue
        finally:
            cluster.down()
        if leaked := leaked_files(folder, cluster.token):
            raise RefusedError(f"the dashboard token stands in {leaked[:5]}: delete {folder} and look at it")
        write_json(task.file, {**result, "minutes": round((time.monotonic() - began) / 60, 1)})
        return True


# ---------------------------------------------------------------- all of them


def run(session: Session, plan: Sequence[Task], make: Callable[[Task, Path, int], Any], lanes: int) -> int:
    """What is missing, `lanes` at a time. Returns how many results are still missing."""
    waiting = [t for t in plan if not t.file.is_file()]
    say(f"{len(plan) - len(waiting)} of {len(plan)} runs are there")
    lock, refused = threading.Lock(), []  # type: ignore[var-annotated]
    stop = threading.Event()

    def work(lane: int) -> None:
        while not stop.is_set():
            with lock:
                if not waiting:
                    return
                task = waiting.pop(0)
            say(f"{task.name}: starting in lane {lane}")
            try:
                perform(session, task, lambda t, folder: make(t, folder, lane))
            except RefusedError as error:
                refused.append(error)
                stop.set()

    def ask_to_stop(*_: object) -> None:
        if stop.is_set():
            raise KeyboardInterrupt
        say("ending after the runs that are under way; Ctrl+C again stops at once")
        stop.set()

    before = (
        signal.signal(signal.SIGINT, ask_to_stop)
        if threading.current_thread() is threading.main_thread()
        else None
    )
    threads = [threading.Thread(target=work, args=(lane,), daemon=True) for lane in range(1, lanes + 1)]
    try:
        for thread in threads:
            thread.start()
        while any(t.is_alive() for t in threads):
            time.sleep(0.2)
    finally:
        if before is not None:
            signal.signal(signal.SIGINT, before)
    if refused:
        raise refused[0]
    return sum(1 for t in plan if not t.file.is_file())


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E3: the assistant in a cluster")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--version", choices=("small", "full"), default="small")
    parser.add_argument(
        "--planted", action="store_true", help="the planted wrong picks instead; needs no model"
    )
    parser.add_argument("--models", type=Path, help="folder with the model file")
    parser.add_argument("--case", action="append", default=[], help="only this case")
    parser.add_argument("--lanes", type=int, default=1, choices=range(1, 7), metavar="1..6")
    parser.add_argument("--plan", action="store_true", help="say what is missing, and stop")
    args = parser.parse_args(argv)
    try:
        if args.lanes > 1 and not args.planted:
            raise RefusedError("one model server per machine: several lanes are for --planted only")
        with open_session(
            args.run_id, "live", version=args.version, planted=args.planted, plan=args.plan
        ) as session:
            plan = [
                t
                for t in tasks(session, args.version, planted=args.planted)
                if args.case in ([], [t.case.id])
            ]
            if args.plan:
                for task in plan:
                    say(f"{task.name}: {'there' if task.file.is_file() else 'missing'}")
                return 0 if all(t.file.is_file() for t in plan) else 3
            if not args.planted:
                check_model(session, args.models)

            def make(task: Task, folder: Path, lane: int) -> LiveCluster:
                return LiveCluster(
                    task.case, session.config, folder, models=args.models, lane=lane, planted=task.planted
                )

            missing = run(session, plan, make, args.lanes)
            session.note("live", event="end", missing=missing)
            return 3 if missing else 0
    except RefusedError as error:
        sys.stderr.write(f"live: {error}\n")
        return 2
    except KeyboardInterrupt:
        say("stopped; look for a cluster that was left behind (testbed/down.sh)")
        return 3


def check_model(session: Session, models: Path | None) -> None:
    from experiments.e3.modelserver import ModelServer

    if models is None:
        raise RefusedError("the live runs need --models, the folder with the model file")
    ModelServer(session.config, models).check("main")


if __name__ == "__main__":
    sys.exit(main())
