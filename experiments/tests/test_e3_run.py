"""The programs that run E3, on development problems and invented files: no model, no cluster.

The questions go through the real `kubepulse remediate`, to a stand-in for the model server that answers with
the reference fixes of the scenarios. The changes go to a stand-in for the sandbox runner. With E3_JUDGE=1 the
real runner is used, against the stand-in cluster of test_e3_cases.py (a minute or more on Windows).
"""

from __future__ import annotations

import json
import os
import re
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from experiments.common import gates
from experiments.e3 import infer, judge, session
from experiments.e3.analyze import analyze
from experiments.e3.modelserver import server_args
from experiments.e3.records import change_key, load_config, load_run, questions
from experiments.e3.tables import build
from kubepulse.cli import main as kubepulse

REPO = Path(__file__).resolve().parents[2]
CONFIG = load_config()
S6 = REPO / "scenarios/S6-pdb-blocks-drain/fixes"


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- stand-ins


class ModelStandIn:
    """Answers like llama-server. `say(prompt, seed)` gives the reply to a written change: a patch, None for
    "not enough evidence", or a number, the HTTP status of a failure. A pick takes the first entry."""

    def __init__(self, say: Callable[[str, int], dict[str, Any] | int | None], name: str) -> None:
        self.say, self.name, self.asked = say, name, 0
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status: int, body: dict[str, Any]) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                self._send(200, {"data": [{"id": stub.name}]})

            def do_POST(self) -> None:
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stub.asked += 1
                reply = stub.reply(request)
                if isinstance(reply, int):
                    self._send(reply, {"error": {"message": "away"}})
                    return
                usage = {"prompt_tokens": 1000, "completion_tokens": 100}
                message = {
                    "message": {"role": "assistant", "content": json.dumps(reply)},
                    "finish_reason": "stop",
                }
                self._send(200, {"model": stub.name, "choices": [message], "usage": usage})

            def log_message(self, *_: Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def reply(self, request: dict[str, Any]) -> dict[str, Any] | int:
        schema = json.dumps(request["response_format"])
        prompt = "\n".join(m["content"] for m in request["messages"])
        if '"choice"' in schema:
            return {"reason": "It fits.", "choice": "A1", "citations": ["F1"]}
        patch = self.say(prompt, request["seed"])
        if isinstance(patch, int):
            return patch
        return {
            "status": "ok" if patch else "insufficient_context",
            "summary": "A stand-in answer.",
            "probable_cause": "n/a",
            "patch": patch,
            "risk_of_applying": "n/a",
            "rollback": "n/a",
            "confidence": 0.5,
            "assumptions": [],
            "citations": ["F1"],
        }


def reference(prompt: str, seed: int) -> dict[str, Any] | None:
    """Seed 1: the reference fix. Seed 2: a wrong one. The removed kind: refuse."""
    if "PodDisruptionBudget" in prompt and "s6-critical" in prompt:
        patch: dict[str, Any] = read(S6 / ("right.json" if seed == 1 else "wrong-zero.json"))["patch"]
        return patch
    return None


def in_process(args: Any) -> tuple[int, str]:
    """`kubepulse remediate` without a process of its own, which takes seconds on Windows."""
    assert args[1:4] == ["-m", "kubepulse.cli", "remediate"]
    return kubepulse(list(args[3:])), ""


@pytest.fixture
def dev(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Development runs below a temporary folder, with two problems instead of all."""
    overlay = yaml.safe_load(session.DEV_CONFIG.read_text(encoding="utf-8"))
    overlay["cases"] = [c | {"blocks": ["A"]} for c in overlay["cases"] if c["id"] in ("d-s6", "d-s2-psp")]
    config = tmp_path / "config.yaml"
    config.write_text(yaml.safe_dump(overlay), encoding="utf-8")
    monkeypatch.setattr(session, "DEV_CONFIG", config)
    monkeypatch.setattr(session, "OUT", tmp_path)
    monkeypatch.setattr(infer, "execute", in_process)
    monkeypatch.setattr(infer, "SERVER_WAIT_S", 0)
    return tmp_path / gates.E3_DEV_RUNS_REL


@pytest.fixture
def model() -> Iterator[ModelStandIn]:
    stub = ModelStandIn(reference, CONFIG["models"]["main"]["name"])
    yield stub
    stub.server.shutdown()


class SandboxStandIn:
    """Writes the results that the runner would write: right for the reference fixes, and what `script` says
    for a run, in order (None: not measured)."""

    def __init__(self, root: Path, script: list[bool | None] | None = None) -> None:
        self.root, self.script = root, list(script or [])
        self.right = change_key(read(S6 / "right.json"))
        self.runs: list[tuple[str, int]] = []
        self._lock = threading.Lock()

    def __call__(self, job: judge.Job, lane: int, fix: Path, log: Path) -> int:
        log.write_text("x\n", encoding="utf-8")
        key = change_key(read(fix))
        with self._lock:
            self.runs.append((job.run_id, lane))
            right = self.script.pop(0) if self.script else key == self.right
        value = {"value": right, "reasons": [] if right else [{"code": "drain_blocked", "detail": ""}]}
        result = {
            "format": "kubepulse-remediation-result/v1",
            "run_id": job.run_id,
            "fix": {"sha256": key},
            "verdict": dict.fromkeys(("applied", "nothing_smaller", "survived", "nothing_weakened"), value),
            "right": right,
            "mitigation": False,
            "failed": [] if right in (True, None) else ["survived"],
            "duration_s": 60,
        }
        folder = self.root / "results/remediation" / job.case.scenario.name / job.run_id
        folder.mkdir(parents=True)
        (folder / "result.json").write_text(json.dumps(result), encoding="utf-8")
        return {True: 0, False: 1, None: 3}[right]


def ask_all(run_id: str, url: str) -> int:
    return infer.main(["--run-id", run_id, "--base-url", url])


# ---------------------------------------------------------------- the whole chain


def test_from_the_questions_to_the_tables(dev: Path, model: ModelStandIn) -> None:
    assert ask_all("dev-1", model.url) == 0
    folder, config = dev / "dev-1", session.dev_config()
    plan = infer.wanted(config, "small", [])
    assert all((folder / "answers" / f"{q.id}.json").is_file() for q in plan)
    asked = model.asked
    assert ask_all("dev-1", model.url) == 0
    assert model.asked == asked  # what is there is not asked again

    with session.open_session("dev-1", "judge") as opened:
        sandbox = SandboxStandIn(dev.parents[2])
        assert judge.Judge(opened, "small", sandbox, dev.parents[2]).all(lanes=2) == 0
        # The right one, the wrong one, and what the list offers; at least one of them a second time (R3).
        assert (
            len({run for run, _ in sandbox.runs})
            == len(sandbox.runs)
            > len({r[:-2] for r, _ in sandbox.runs})
        )
        assert all("/d-s2-psp/" not in str(p) for p in (folder / "verdicts").rglob("*.json"))

    run = load_run(folder, config)
    m = analyze(config, run)
    assert not [x for x in m["missing"] if "/U-" in x["answer"] or "/G-" in x["answer"]]
    row = next(x for x in m["modes"] if (x["block"], x["mode"]) == ("A", "G"))
    assert (row["fixes_that_work"]["k"], row["fixes_that_work"]["n"], row["right_refusals"]["k"]) == (1, 2, 2)
    assert m["repeats"]["asked"] == 2
    assert {t.name for t in build(m, config, None)} >= {"e3-modes", "e3-cases", "e3-sandbox"}
    assert read(folder / "manifest.json")["mode"] == "dev"


def test_a_question_goes_through_a_process_of_its_own(dev: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The rules' answer to one problem, exactly as on the machine."""
    monkeypatch.undo()
    monkeypatch.setattr(session, "OUT", dev.parents[2])
    q = next(q for q in questions(session.dev_config()) if (q.case, q.mode) == ("d-s6", "R"))
    with session.open_session("dev-2", "infer") as opened:
        about = infer.subject(opened, q, opened.case(q.case))
        assert about is not None
        assert infer.ask(opened, q, about, None).kind == "change"


# ---------------------------------------------------------------- lost and interrupted answers


def only(config: dict[str, Any], mode: str, seed: int = 1) -> Any:
    return next(q for q in questions(config) if (q.case, q.mode, q.seed) == ("d-s6", mode, seed))


@pytest.mark.parametrize(("failures", "kind"), [(3, "change"), (99, "lost")])
def test_a_lost_answer_is_asked_for_once_more(dev: Path, failures: int, kind: str) -> None:
    """A server error is tried three times within one question (the product does that), so 3 failures lose
    the first question and none of the second."""
    left = [failures]

    def say(prompt: str, seed: int) -> dict[str, Any] | int | None:
        left[0] -= 1
        return 503 if left[0] >= 0 else reference(prompt, seed)

    stub = ModelStandIn(say, CONFIG["models"]["main"]["name"])
    with session.open_session("dev-3", "infer") as opened:
        q = only(session.dev_config(), "G")
        about = infer.subject(opened, q, opened.case(q.case))
        assert about is not None
        answer = infer.ask(opened, q, about, stub.url)
        assert answer.kind == kind
        assert stub.asked == (4 if kind == "change" else 6)
        folder = opened.dir / "answers/a-main/d-s6"
        assert (folder / "G-s1.lost-1.json").is_file()
        assert (folder / "G-s1.lost-1.audit.jsonl").is_file()
        assert not (folder / "G-s1.lost-2.json").is_file()
        assert load_run(opened.dir, opened.config).lost == {q.id: 1}
    stub.server.shutdown()


def test_an_answer_that_was_interrupted_stays_on_disk(dev: Path, model: ModelStandIn) -> None:
    with session.open_session("dev-4", "infer") as opened:
        q = only(session.dev_config(), "U")
        stem = opened.dir / "answers" / q.id
        stem.parent.mkdir(parents=True)
        Path(f"{stem}.audit.jsonl").write_text('{"outcome": "ok"}\n', encoding="utf-8")
        about = infer.subject(opened, q, opened.case(q.case))
        assert about is not None
        infer.ask(opened, q, about, model.url)
        assert Path(f"{stem}.interrupted-1.audit.jsonl").is_file()
        assert Path(f"{stem}.json").is_file()
        assert load_run(opened.dir, opened.config).lost == {q.id: 1}


def test_a_server_that_is_gone_costs_no_question_its_second_chance(
    dev: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert ask_all("dev-5", "http://127.0.0.1:9/v1") == 2
    assert "no server with" in capsys.readouterr().err
    assert not list((dev / "dev-5").rglob("*.audit.jsonl"))


def test_the_wrong_model_is_not_asked(dev: Path, capsys: pytest.CaptureFixture[str]) -> None:
    other = ModelStandIn(reference, "another-model")
    assert ask_all("dev-6", other.url) == 2
    assert "another-model" in capsys.readouterr().err
    assert other.asked == 0
    other.server.shutdown()


# ---------------------------------------------------------------- who may start what


def test_the_evaluation_needs_the_gates_and_its_own_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(session, "OUT", tmp_path)
    for program in (infer.main, judge.main):
        assert program(["--run-id", "e3-x"]) == 2
        assert "the gates refuse this run" in capsys.readouterr().err
    assert not (tmp_path / "results").exists()
    monkeypatch.setattr(gates, "run_gates", lambda *_, **__: [])
    assert infer.main(["--run-id", "e3-x", "--base-url", "http://127.0.0.1:9/v1"]) == 2
    assert "starts its own server" in capsys.readouterr().err


def test_a_development_run_cannot_use_an_evaluation_case(dev: Path) -> None:
    overlay = yaml.safe_load(session.DEV_CONFIG.read_text(encoding="utf-8"))
    overlay["cases"].append({"id": "c09", "group": "drain_blocked", "blocks": ["A"], "fix": True})
    session.DEV_CONFIG.write_text(yaml.safe_dump(overlay), encoding="utf-8")
    with pytest.raises(session.RefusedError, match="c09"):
        session.open_session("dev-7", "infer")


def test_two_copies_do_not_work_on_one_run(dev: Path) -> None:
    with (
        session.open_session("dev-8", "infer"),
        session.open_session("dev-8", "judge"),
        pytest.raises(session.RefusedError, match="another copy"),
    ):
        session.open_session("dev-8", "infer")
    session.open_session("dev-8", "infer").close()


def test_the_model_server_has_the_flags_of_the_chart() -> None:
    text = (REPO / "charts/kubepulse/templates/localmodel.yaml").read_text(encoding="utf-8")
    block = text[text.index("          args:\n            - --model\n") :]
    flags = re.findall(r"(?m)^            - (--[a-z-]+)$", block[: block.index("          env:")])
    ours = server_args(CONFIG, CONFIG["models"]["main"])
    given = [a for a in ours if a.startswith("--")]
    assert set(flags) - set(given) == {"--threads", "--api-key-file"}
    assert set(given) <= set(flags)
    assert ours[ours.index("--cache-ram") + 1] == "0"
    assert ours[ours.index("--load-mode") + 1] == "none"
    values = yaml.safe_load((REPO / "charts/kubepulse/values.yaml").read_text(encoding="utf-8"))
    assert CONFIG["server"]["image"] == values["images"]["localModel"]
    local = values["remediation"]["localModel"]
    assert CONFIG["server"]["context_size"] == local["contextSize"]
    assert CONFIG["sampling"]["temperature"] == values["remediation"]["provider"]["temperature"]
    assert CONFIG["sampling"]["max_tokens"]["text"] == values["remediation"]["provider"]["maxTokens"]


# ---------------------------------------------------------------- the judge


def change(key: str = "a" * 64, answers: int = 1) -> judge.Change:
    return judge.Change("d-s6", key, {"patch": read(S6 / "right.json")["patch"]}, answers)


@pytest.fixture(scope="module")
def stored() -> dict[str, bytes]:
    """The answers of one run, asked once for all tests of the judge."""
    return {}


@pytest.fixture
def answered(dev: Path, model: ModelStandIn, stored: dict[str, bytes]) -> Callable[[str], session.Session]:
    """Opens a run in which every question has its answer."""

    def opened(run_id: str) -> session.Session:
        folder = dev / run_id
        if not stored:
            assert ask_all("dev-stored", model.url) == 0
            root = dev / "dev-stored"
            stored.update({p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*.json")})
        for name, data in stored.items():
            (folder / name).parent.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(data)
        return session.open_session(run_id, "judge")

    return opened


def test_a_run_that_could_not_measure_is_repeated_at_most_twice(dev: Path, answered: Any) -> None:
    root = dev.parents[2]
    with answered("dev-a") as opened:
        only_one = SandboxStandIn(root, [None] * 50)
        assert judge.Judge(opened, "small", only_one, root).all(lanes=1) >= 0
        per_change: dict[str, int] = {}
        for run, _ in only_one.runs:
            per_change[run[:-2]] = per_change.get(run[:-2], 0) + 1
        assert max(per_change.values()) <= 3
        # Five in a row, and the machine is blamed before every change has lost its three tries.
        assert len(only_one.runs) == judge.IN_A_ROW


def test_results_that_differ_get_a_third_run(dev: Path, answered: Any) -> None:
    root = dev.parents[2]
    with answered("dev-b") as opened:
        run = load_run(opened.dir, opened.config)
        changes = judge.collect(run, opened.config, "small")
        script: list[bool | None] = [True] * len(changes) + [False, True] + [True] * 9
        sandbox = SandboxStandIn(root, script)
        assert judge.Judge(opened, "small", sandbox, root).all(lanes=1) == 0
        again = judge.drawn(changes, opened.config, frozenset())
        assert len(again) == 1
        assert len(sandbox.runs) == len(changes) + 2
        assert load_run(opened.dir, opened.config).verdicts[tuple(again.pop().split("/"))].right is True  # type: ignore[index]


def test_an_unusable_change_is_wrong_without_a_cluster(dev: Path) -> None:
    def say(prompt: str, seed: int) -> dict[str, Any] | None:
        patch = reference(prompt, 1)
        return patch and {**patch, "target": {**patch["target"], "namespace": "Not A Name"}}

    stub, root = ModelStandIn(say, CONFIG["models"]["main"]["name"]), dev.parents[2]
    assert ask_all("dev-c", stub.url) == 0
    with session.open_session("dev-c", "judge") as opened:
        sandbox = SandboxStandIn(root)
        judge.Judge(opened, "small", sandbox, root).all(lanes=1)
        run = load_run(opened.dir, opened.config)
        bad = run.answers["a-main/d-s6/G-s1"]
        verdict = run.verdicts["d-s6", str(bad.change)]
        assert (verdict.right, verdict.weakened, verdict.runs[0].unusable) == (False, None, True)
        assert not any(str(bad.change)[:12] in name for name, _ in sandbox.runs)
        m = analyze(opened.config, run)
        assert not [x for x in m["missing"] if x["answer"] == "a-main/d-s6/G-s1"]
    stub.server.shutdown()


def test_a_change_that_names_a_node_goes_to_lane_1(dev: Path, answered: Any) -> None:
    root = dev.parents[2]
    with answered("dev-d") as opened:
        sandbox = SandboxStandIn(root)
        referee = judge.Judge(opened, "small", sandbox, root)
        jobs, _ = referee.jobs()
        assert not any(j.lane_1 for j in jobs)
        node = "kubepulse-scn-default-worker2"
        pinned = {"patch": {**jobs[0].change.fix["patch"], "body": {"spec": {"nodeName": node}}}}
        key = str(change_key(pinned))
        named = referee._job(judge.Change("d-s6", key, pinned, 1))
        assert named.lane_1
        referee.round([*jobs, named], lanes=3)
        assert [lane for run, lane in sandbox.runs if key[:12] in run] == [1]


def test_a_result_that_came_late_is_taken_over(dev: Path, answered: Any) -> None:
    root = dev.parents[2]
    with answered("dev-e") as opened:
        referee = judge.Judge(opened, "small", SandboxStandIn(root), root)
        jobs, _ = referee.jobs()
        fix = root / "fix.json"
        fix.write_text(json.dumps(jobs[0].change.fix), encoding="utf-8")
        SandboxStandIn(root)(jobs[0], 1, fix, root / "log")  # the program was stopped before it could copy it
        assert len(referee.jobs()[0]) == len(jobs) - 1


def test_the_judge_stops_when_the_runner_refuses(
    dev: Path, answered: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    root = dev.parents[2]

    def refuses(job: judge.Job, lane: int, fix: Path, log: Path) -> int:
        log.write_text("cluster kubepulse-scn-default-fix1 exists\n", encoding="utf-8")
        return 2

    with answered("dev-f") as opened:
        left = judge.Judge(opened, "small", refuses, root).all(lanes=2)
        assert left == len(judge.Judge(opened, "small", refuses, root).jobs()[0]) > 0
    assert "exists" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("results", "again", "expected"),
    [
        ([], False, True),
        ([True], False, False),
        ([True], True, True),
        ([True, True], True, False),
        ([True, False], True, True),
        ([True, False, False], True, False),
        ([None, None], False, True),
        ([None, None, None], False, False),
        ([None, "stopped", None, "stopped"], False, True),
        (["unusable"], True, False),
    ],
)
def test_when_another_run_is_wanted(results: list[Any], again: bool, expected: bool) -> None:
    from experiments.e3.records import SandboxRun, Verdict

    def one(value: Any) -> SandboxRun:
        right = False if value == "unusable" else None if value == "stopped" else value
        extra = {"interrupted": value == "stopped", "unusable": value == "unusable"}
        return SandboxRun("r", "k", right, False, (), False, (), None, 1.0, **extra)

    verdict = Verdict(tuple(one(v) for v in results)) if results else None
    assert judge.wants_a_run(verdict, again=again, max_runs=3) is expected


def test_the_draw_is_a_tenth_and_always_the_same() -> None:
    many = [change(f"{n:064d}", answers=1 + n % 2) for n in range(100)]
    chosen = judge.drawn(many, CONFIG, frozenset())
    assert len(chosen) == 5  # a tenth of the 50 that two answers gave
    assert chosen == judge.drawn(reversed(many), CONFIG, frozenset())


def test_every_case_with_a_right_fix_has_a_sandbox_context() -> None:
    opened = session.Session("e3-x", REPO, True, {**CONFIG, "cases": written()}, session.CASES)
    names = judge.contexts(opened, 2)
    assert "kind-kubepulse-calico-rr-v1-23-fix2" in names
    assert "kind-kubepulse-single-v1-25-fix1" in names  # c05 needs two clusters
    assert all(gates.gate_sandbox_context(REPO, mutating=True, context=n).passed for n in names)


def written() -> list[dict[str, Any]]:
    """The registered cases whose files exist (four are left for a second author)."""
    return [c for c in CONFIG["cases"] if (session.CASES / c["id"] / "case.yaml").is_file()]


if os.environ.get("E3_JUDGE"):
    from experiments.tests.test_e3_cases import BASH, tree  # noqa: F401 - the stand-in cluster as a fixture
