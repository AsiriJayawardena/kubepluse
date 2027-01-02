"""Asks every question of the plan that is not asked in a live cluster (PREREG E3.4, E3.7, E3.9).

    VIRTUAL_ENV= uv run --project core python -m experiments.e3.infer --run-id e3-2027-01-05 --models ~/models
    VIRTUAL_ENV= uv run --project core python -m experiments.e3.infer --run-id dev-1 --base-url http://127.0.0.1:8095/v1

Every question is one `kubepulse remediate`, the product's own code path, and one question is asked at a time.
With `--models` this program starts the chart's model server itself (experiments/e3/modelserver.py). The
evaluation needs that, because the repeated questions (`a-repeat`) are asked after a restart.

What is there is kept, so the program can be stopped and started again. A lost answer (R1 of E3.9: no
connection, or a server error) stays beside the others and is asked for once more. Before each question the
server has to be there: a server that is gone stops the program and costs no question its second chance.

Questions about block B need the live run of the same case first, because they repeat what was asked there.
Files: experiments/e3/README.md, "Results".

Exit codes: 0 everything that could be asked is there, 3 something still has to be asked, 2 refused.
"""

from __future__ import annotations

import argparse
import dataclasses
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Final

from experiments.e3.modelserver import ModelServer, answers
from experiments.e3.records import (
    Answer,
    Question,
    asked_dir,
    check_settings,
    parse_answer,
    questions,
    read_json,
)
from experiments.e3.session import REPO, Case, RefusedError, Session, open_session

SERVER_WAIT_S: Final = 180


def say(line: str) -> None:
    sys.stdout.write(f"[infer {time.strftime('%H:%M:%S', time.gmtime())}] {line}\n")
    sys.stdout.flush()


# ---------------------------------------------------------------- one question


def subject(session: Session, question: Question, case: Case) -> list[str] | None:
    """The options that say what the question is about. Block A asks about the stored cluster of the case.
    Block B asks again what was asked in the live run; None as long as that has not happened."""
    if question.block == "A":
        return [
            "--snapshot",
            str(case.snapshot),
            "--target",
            case.target,
            "--finding",
            case.doc["finding"]["kb_id"],
        ]
    asked = asked_dir(session.dir, question.case)
    if not (asked / "question.json").is_file():
        return None
    about = read_json(asked / "question.json")
    lists = about["operator_lists"]
    allowed = [x for ns in lists["namespaces"] for x in ("--allow-namespace", ns)]
    allowed += [x for obj in lists["objects"] for x in ("--allow-object", obj)]
    if about["trigger"] == "incident":
        return ["--snapshot", str(asked / "snapshot"), "--incident", str(asked / "incident.json"), *allowed]
    return [
        "--snapshot",
        str(asked / "snapshot"),
        "--target",
        about["target"],
        "--finding",
        about["finding"],
        *allowed,
    ]


def command(
    config: Mapping[str, Any], question: Question, about: Sequence[str], base_url: str | None, stem: Path
) -> list[str]:
    """`kubepulse remediate` for this question; `stem` + `.audit.jsonl` and `.part` get the files."""
    mode, sampling = config["modes"][question.mode], config["sampling"]
    lists = mode["answer"] == "list"
    options = [*about, "--kb", str(REPO / "kb"), "--mode", mode["answer"], "--seed", str(question.seed)]
    if lists:
        options += ["--by", mode["picker"]]
    if question.model is not None:
        options += ["--evidence", mode["evidence"]]
        options += ["--none", sampling["none"]] if lists else ["--second-try", sampling["second_try"]]
        options += ["--temperature", str(sampling["temperature"])]
        options += ["--max-tokens", str(sampling["max_tokens"][mode["answer"]])]
        options += ["--timeout", str(sampling["timeout_s"]), "--base-url", str(base_url)]
        options += ["--model", config["models"][question.model]["name"], "--audit", f"{stem}.audit.jsonl"]
    program = mode.get("program", "kubepulse.cli")  # another one only in after/config.yaml
    return [sys.executable, "-m", program, "remediate", *options, "--out", f"{stem}.part"]


def execute(args: Sequence[str]) -> tuple[int, str]:
    """(exit code, what it said) of one command."""
    done = subprocess.run(  # noqa: S603 - our own program
        list(args), cwd=REPO, capture_output=True, text=True, encoding="utf-8", check=False
    )
    return done.returncode, done.stderr


def _aside(stem: Path, kind: str) -> None:
    """Keep an attempt that does not count, under the next free number."""
    number = 1
    while any(stem.parent.glob(f"{stem.name}.{kind}-{number}.*")):
        number += 1
    for old, new in ((".part", ".json"), (".audit.jsonl", ".audit.jsonl")):
        path = Path(f"{stem}{old}")
        if path.is_file():
            path.replace(f"{stem}.{kind}-{number}{new}")


def ask(session: Session, question: Question, about: Sequence[str], base_url: str | None) -> Answer:
    """One answer, on disk under its final name when this returns."""
    stem = session.dir / "answers" / question.id
    stem.parent.mkdir(parents=True, exist_ok=True)
    if Path(f"{stem}.part").is_file() or Path(f"{stem}.audit.jsonl").is_file():
        _aside(stem, "interrupted")  # this program was stopped in the middle of the answer
    again = int(session.config["sampling"]["ask_again"])
    while True:
        lost = len(list(stem.parent.glob(f"{stem.name}.lost-*.json")))
        args = command(session.config, question, about, base_url, stem)
        code, said = execute(args)
        if code not in (0, 1):
            raise RefusedError(f"{question.id}: kubepulse remediate refused it: {said.strip()[-600:]}")
        doc = read_json(Path(f"{stem}.part"))
        check_settings(question, doc, session.config)
        answer = parse_answer(doc)
        if answer.kind == "lost" and lost < again:
            _aside(stem, "lost")
            wait_for(session.config, question, base_url)
            continue
        Path(f"{stem}.part").replace(f"{stem}.json")
        return answer


def wait_for(config: Mapping[str, Any], question: Question, base_url: str | None) -> None:
    """The server has to be there, with the right model, before a question is sent."""
    if question.model is None:
        return
    name = config["models"][question.model]["name"]
    until = time.monotonic() + SERVER_WAIT_S
    while name not in (found := answers(str(base_url)) or []):
        if time.monotonic() > until:
            raise RefusedError(f"no server with {name} at {base_url} (it has {found or 'no answer'})")
        time.sleep(3)


# ---------------------------------------------------------------- all of them


def repeats(config: Mapping[str, Any]) -> Iterator[Question]:
    """The questions of `repeat` in config.yaml, under their own request."""
    repeat = config["repeat"]
    for q in questions(config):
        if (q.request, q.mode, q.seed) == (repeat["of"], repeat["mode"], repeat["seed"]):
            yield dataclasses.replace(q, request=repeat["id"])


def wanted(config: Mapping[str, Any], version: str, only: Sequence[str]) -> list[Question]:
    """What this program asks, in its order: the repeats come last, after a restart."""
    asked = [q for q in questions(config) if not q.live and q.version == version]
    if version == "small":
        asked += repeats(config)
    return [q for q in asked if not only or q.request in only]


def run(session: Session, plan: Sequence[Question], server: ModelServer | None, base_url: str | None) -> int:
    """Asks what is missing. Returns how many questions could not be asked yet."""
    todo = [q for q in plan if not (session.dir / "answers" / f"{q.id}.json").is_file()]
    say(f"{len(plan) - len(todo)} of {len(plan)} answers are there")
    waiting: dict[str, None] = {}
    restarted, spent, asked = False, 0.0, 0
    for number, question in enumerate(todo, 1):
        about = subject(session, question, session.case(question.case))
        if about is None:
            waiting[question.case] = None
            continue
        if question.model is not None and server is not None:
            repeat = question.request == session.config["repeat"]["id"]
            if server.running != question.model or (repeat and not restarted):
                say(f"starting the model server with {session.config['models'][question.model]['name']}")
                server.start(question.model)
                session.note(
                    "infer", event="server", model=question.model, cpus_of_server=server.cpus or "all"
                )
            restarted = restarted or repeat
            base_url = server.base_url
        wait_for(session.config, question, base_url)
        began = time.monotonic()
        answer = ask(session, question, about, base_url)
        took = time.monotonic() - began
        if question.model is not None:
            spent, asked = spent + took, asked + 1
        left = sum(1 for q in todo[number:] if q.model is not None)
        rest = f"; {left} left, about {left * spent / asked / 3600:.1f} h" if asked and left else ""
        say(f"{question.id}: {answer.kind} in {took:.0f} s ({number} of {len(todo)}{rest})")
    if waiting:
        say(f"these cases wait for their live run: {', '.join(waiting)}")
    return sum(1 for q in plan if not (session.dir / "answers" / f"{q.id}.json").is_file())


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E3: ask the model")
    parser.add_argument("--run-id", required=True, help="e3-... for the evaluation, dev-... for development")
    parser.add_argument("--version", choices=("small", "full"), default="small")
    parser.add_argument("--request", action="append", default=[], help="only this request of config.yaml")
    where = parser.add_mutually_exclusive_group()
    where.add_argument("--models", type=Path, help="folder with the model files; the server is started here")
    where.add_argument("--base-url", help="a server that runs already (development runs only)")
    parser.add_argument(
        "--cpus", default="", help="processors of the model server, such as 0-7 (default: all)"
    )
    args = parser.parse_args(argv)
    server = None
    try:
        with open_session(args.run_id, "infer", version=args.version, requests=args.request) as session:
            plan = wanted(session.config, args.version, args.request)
            if session.final and args.base_url:
                raise RefusedError("the evaluation starts its own server: give --models")
            if args.models:
                server = ModelServer(session.config, args.models, cpus=args.cpus)
            elif not args.base_url:
                plan = [q for q in plan if q.model is None]
                say("no server given: only the questions that need no model")
            elif any(q.request == session.config["repeat"]["id"] for q in plan):
                say("the repeated questions follow without a restart, because the server is not ours")
            missing = run(session, plan, server, args.base_url)
            session.note("infer", event="end", missing=missing)
    except RefusedError as error:
        sys.stderr.write(f"infer: {error}\n")
        return 2
    except KeyboardInterrupt:
        say("stopped; the same command goes on from here")
        return 3
    finally:
        if server is not None and server.running is not None:
            server.stop()
    return 3 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
