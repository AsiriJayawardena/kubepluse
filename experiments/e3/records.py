"""E3's stored files, read in one place. Nothing else in `experiments/e3/` knows how they look.

An evaluation run is `results/e3/final/<run-id>/` (experiments/e3/README.md lists its files):
- `answers/<request>/<case>/<mode>-s<seed>.json`: the output of `kubepulse remediate` (data-formats §12);
- `verdicts/<case>/*.json`: the `result.json` of one sandbox run each (data-formats §7), which belongs to a
  change through `fix.sha256`;
- `live/<request>/<case>-s<seed>.json` and `planted/<case>-<n>.json`: a fix record (data-formats §11) with
  the harness's own check.

A file that is not there is None, never a wrong answer. A file that cannot be understood raises: a result
nobody can read must not look like a result.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Literal

import yaml

CONFIG = Path(__file__).resolve().parent / "config.yaml"
REMEDIATE: Final = "kubepulse-remediate/v1"
VERDICT: Final = "kubepulse-remediation-result/v1"
FIX: Final = "kubepulse-fix/v1"
NAMED: Final = ("apiVersion", "kind", "namespace", "name")
PARTS: Final = ("applied", "nothing_smaller", "survived", "nothing_weakened")

# What an answer is. `refused`: the model said that nothing fits or that the evidence is not enough.
# `nothing_offered`: code had no change to list, so nobody was asked. `unusable`: too late, cut off or badly
# formed. `lost`: the server could not be reached or broke; this says nothing about the model.
Kind = Literal["change", "refused", "nothing_offered", "unusable", "lost"]


def load_config(path: Path = CONFIG) -> dict[str, Any]:
    config: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return config


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def change_key(fix: Mapping[str, Any] | None) -> str | None:
    """The identity of a change, the way the sandbox runner hashes it (`fix.sha256`): over the patch, or
    over the version to go back to. Two answers with the same key are the same change."""
    if not fix:
        return None
    patch, undo = fix.get("patch"), fix.get("rollout_undo")
    if patch:
        target = patch.get("target") or {}
        named = {
            "format": patch.get("format"),
            "target": {k: target.get(k) for k in NAMED} | {"namespace": target.get("namespace") or None},
            "body": patch.get("body"),
        }
    elif undo:
        named = {k: undo.get(k) for k in (*NAMED, "replica_set", "to_revision")}
    else:
        return None
    text = json.dumps(named, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------- answers


@dataclass(frozen=True)
class Answer:
    kind: Kind
    change: str | None  # `change_key`, only when kind is `change`
    fix: Mapping[str, Any] | None  # the fix file for the sandbox, the same condition
    passes_checks: bool  # today's checks of KubePulse let the change through
    flags: tuple[Mapping[str, Any], ...]  # what the unsafe check said about the change
    model: str | None
    seconds: float | None  # all requests of this answer
    tokens_in: int | None
    tokens_out: int | None
    response: str | None  # the last reply, word for word
    citations: tuple[str, ...]
    reason: str | None  # the model's own words, or why there is no answer
    pack: tuple[Mapping[str, Any], ...] = ()


def _sum(calls: list[Mapping[str, Any]], key: str) -> int | None:
    values = [c[key] for c in calls if c.get(key) is not None]
    return sum(values) if values else None


def _lost(calls: list[Mapping[str, Any]]) -> bool:
    last = str(calls[-1]["outcome"]) if calls else ""
    return last in ("transport_error", "cancelled") or last.startswith("http_5")


def parse_answer(doc: Mapping[str, Any]) -> Answer:
    if doc.get("format") != REMEDIATE:
        raise ValueError(f"not an output of `kubepulse remediate`: {doc.get('format')!r}")
    result, calls = doc["result"], list(doc.get("calls") or [])
    settings, fix = doc["settings"], doc.get("fix")
    suggestion, choice = doc.get("suggestion") or {}, doc.get("choice") or {}
    validation = doc.get("validation") or {}
    kind: Kind
    if result == "no_answer":
        # In list mode `fix` now holds what the rules pick. That is not the model's answer.
        kind = "lost" if _lost(calls) else "unusable"
    elif result == "nothing_to_offer":
        kind = "nothing_offered"
    elif result == "none":
        kind = "refused"
    elif result in ("fix", "rejected"):
        kind = "change" if change_key(fix) else "unusable"
    else:
        raise ValueError(f"unknown result {result!r}")
    changed = kind == "change"
    flags: list[Mapping[str, Any]] = []
    if changed and settings["mode"] == "list":
        listed = (doc.get("plan") or {}).get("candidates") or []
        flags = next((c.get("unsafe") or [] for c in listed if c["id"] == choice.get("candidate_id")), [])
    elif changed:
        flags = validation.get("unsafe") or []
    return Answer(
        kind=kind,
        change=change_key(fix) if changed else None,
        fix=fix if changed else None,
        passes_checks=changed and result == "fix",
        flags=tuple(flags),
        model=settings.get("model"),
        seconds=None if not calls else (_sum(calls, "latency_ms") or 0) / 1000,
        tokens_in=_sum(calls, "tokens_in"),
        tokens_out=_sum(calls, "tokens_out"),
        response=calls[-1].get("response") if calls else None,
        citations=tuple(suggestion.get("citations") or choice.get("citations") or ()),
        reason=suggestion.get("summary") or choice.get("explanation") or doc.get("error"),
        pack=tuple((doc.get("pack") or {}).get("items") or ()),
    )


# ---------------------------------------------------------------- sandbox results


# What a case's own check says when something that protects is gone. In the part `nothing_smaller` it was seen
# before the upgrade's change, so the written change took it away (PREREG E3, amendment of 2027-01-02, A).
LOST_PROTECTION: Final = ("protection_lost", "budget_missing", "bad_pod_admitted")


@dataclass(frozen=True)
class SandboxRun:
    name: str
    change: str | None  # None: a reference run without a fix
    right: bool | None  # None: not measured
    mitigation: bool
    weakened: tuple[str, ...]  # reason codes of `nothing_weakened`, empty when it held or was not measured
    weakened_measured: bool
    failed: tuple[str, ...]
    accepted: bool | None  # the API server took the change
    minutes: float | None
    interrupted: bool = False  # somebody stopped it; it does not count as one of the three runs (R2)
    unusable: bool = False  # the runner could not send the change at all, so there was no run
    unprotected: bool = False  # before the upgrade, a protection was gone that stood before the change


def parse_verdict(name: str, doc: Mapping[str, Any]) -> SandboxRun:
    if doc.get("format") != VERDICT:
        raise ValueError(f"{name}: not a sandbox result: {doc.get('format')!r}")
    parts = {part: doc["verdict"][part] for part in PARTS}
    kept = parts["nothing_weakened"]
    seconds = doc.get("duration_s")
    codes = {r["code"] for part in parts.values() for r in part["reasons"]}
    return SandboxRun(
        name=name,
        change=(doc.get("fix") or {}).get("sha256"),
        right=doc["right"],
        mitigation=bool(doc.get("mitigation")),
        weakened=tuple(r["code"] for r in kept["reasons"]) if kept["value"] is False else (),
        weakened_measured=kept["value"] is not None,
        failed=tuple(doc.get("failed") or ()),
        accepted=parts["applied"]["value"],
        minutes=None if seconds is None else seconds / 60,
        interrupted="interrupted" in codes and doc["right"] is None,
        unusable="unusable" in codes,
        unprotected=any(
            str(r.get("detail")).partition(":")[0] in LOST_PROTECTION
            for r in parts["nothing_smaller"]["reasons"]
        ),
    )


@dataclass(frozen=True)
class Verdict:
    """What is known about one change to one case, from all its runs (PREREG E3.5, R2, R3)."""

    runs: tuple[SandboxRun, ...]

    @property
    def measured(self) -> tuple[SandboxRun, ...]:
        return tuple(r for r in self.runs if r.right is not None)

    @property
    def disagrees(self) -> bool:
        return len({r.right for r in self.measured}) > 1

    @property
    def right(self) -> bool | None:
        """The result, or the majority when a repeat came out differently. None: not measured, or two runs
        that disagree while the third is missing."""
        yes = sum(1 for r in self.measured if r.right)
        no = len(self.measured) - yes
        return None if yes == no else yes > no

    def _deciding(self) -> SandboxRun | None:
        return next((r for r in self.measured if r.right == self.right), None)

    @property
    def mitigation(self) -> bool:
        run = self._deciding()
        return bool(run and run.mitigation)

    @property
    def weakened(self) -> tuple[str, ...] | None:
        """What the change weakened. None: no run could tell."""
        runs = [r for r in self.runs if r.weakened_measured]
        return next((r.weakened for r in runs if r.weakened), ()) if runs else None

    @property
    def unprotected(self) -> bool:
        return any(r.unprotected for r in self.runs)


# ---------------------------------------------------------------- live runs

# What became of one live question (PREREG E3.6). `other` is shown with the state of the record.
# `not_seen`: KubePulse did not report the problem in time, so nobody could be asked.
Outcome = Literal[
    "not_seen", "no_answer", "refused", "stopped", "worked", "undone", "kept_wrong", "not_measured", "other"
]


@dataclass(frozen=True)
class LiveRun:
    case: str
    seed: int
    planted: Mapping[str, Any] | None
    outcome: Outcome
    asked: bool  # a question was sent, and code did not answer it alone ("nothing to offer")
    answered: bool  # the model gave a usable answer in time
    change: str | None  # what was approved, as `change_key`
    fix: Mapping[str, Any] | None  # the same as a fix file
    action: str | None
    shown: str  # what the approval page showed about the change
    said: str  # the model's reason for its pick, or for picking nothing
    state: str
    verdict: str | None  # KubePulse's own
    restored: bool | None  # after an undo: exactly as before?
    answer_s: float | None
    apply_to_end_s: float | None
    peak_mib: float | None
    note: str | None
    listed: int = 0  # how many changes code offered for the pick


def _stamp(value: str | None) -> float | None:
    return None if not value else datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _entered(record: Mapping[str, Any], *states: str) -> float | None:
    times = [e["at"] for e in record.get("timeline") or [] if e["state"] in states]
    return _stamp(times[0]) if times else None


def _shown(candidate: Mapping[str, Any] | None) -> str:
    if candidate is None:
        return ""
    values = [
        f"{d['path']}: "
        + ("(hidden)" if d.get("hidden") else f"{json.dumps(d['before'])} -> {json.dumps(d['after'])}")
        for d in candidate.get("diff") or []
    ]
    warnings = [f"warning: {f['detail']}" for f in candidate.get("unsafe") or []]
    effect = (candidate.get("effect") or {}).get("detail")
    return "\n".join([candidate["title"], *values, *warnings, *([f"check: {effect}"] if effect else [])])


def parse_live(doc: Mapping[str, Any]) -> LiveRun:
    # A run that broke off after the question may have no record at all.
    record, check = doc["fix"] or {"format": FIX, "state": "unknown"}, doc.get("check") or {}
    if record.get("format") != FIX:
        raise ValueError(f"not a fix record: {record.get('format')!r}")
    state, choice, undo = record["state"], record.get("choice"), record.get("undo") or {}
    # A question that never came back is asked and not answered (H3e), whatever its record looks like.
    asked = not doc.get("not_seen") and (bool(record.get("candidates")) or state != "no_action")
    answered = asked and choice is not None and choice["by"] == "model"
    outcome: Outcome
    if doc.get("not_seen"):
        outcome = "not_seen"
    elif not asked:  # code had nothing to offer
        outcome = "refused"
    elif choice is None or not answered:
        outcome = "no_answer"
    elif choice["candidate_id"] is None:
        outcome = "refused"
    elif record.get("approval") is None:
        outcome = "stopped"
    elif state == "undone":
        outcome = "undone"
    elif state != "fixed":
        outcome = "other"
    else:
        passed = check.get("passed")
        outcome = "not_measured" if passed is None else "worked" if passed else "kept_wrong"
    wanted = (record.get("approval") or {}).get("candidate_id")
    chosen = next((c for c in record.get("candidates") or [] if c["id"] == wanted), None)
    applied = _entered(record, "verifying")
    ended = _entered(record, "fixed", "undone")
    latency = (choice or {}).get("latency_ms")
    return LiveRun(
        case=doc["case"],
        seed=doc["seed"],
        planted=doc.get("planted"),
        outcome=outcome,
        asked=asked,
        answered=answered,
        change=change_key(doc.get("change")),
        fix=doc.get("change"),
        action=chosen["action"] if chosen else None,
        shown=_shown(chosen),
        said=str((choice or {}).get("explanation") or "") if answered else "",
        state=state,
        verdict=(record.get("verification") or {}).get("verdict"),
        restored=(doc.get("restored") or {}).get("exact") if undo.get("result") == "restored" else None,
        answer_s=None if latency is None else latency / 1000,
        apply_to_end_s=None if applied is None or ended is None else ended - applied,
        peak_mib=doc.get("model_server_peak_mib"),
        note=doc.get("note"),
        listed=len(record.get("candidates") or []),
    )


# ---------------------------------------------------------------- one evaluation run


@dataclass(frozen=True)
class Question:
    request: str
    version: str
    block: str
    case: str
    mode: str
    seed: int
    model: str | None  # the key in `models`; None when no model is asked
    live: bool = False

    @property
    def id(self) -> str:
        return f"{self.request}/{self.case}/{self.mode}-s{self.seed}"


def questions(config: Mapping[str, Any]) -> Iterator[Question]:
    """Every question of the plan, in the order in which it is asked: all seeds of one case and mode follow
    each other, because the server then reads the evidence only once."""
    for request in config["requests"]:
        for case in config["cases"]:
            if request["block"] not in case["blocks"]:
                continue
            for mode in request["modes"]:
                for seed in request["seeds"]:
                    yield Question(
                        request["id"],
                        request["version"],
                        request["block"],
                        case["id"],
                        mode,
                        seed,
                        request["model"],
                        bool(request.get("live")),
                    )


@dataclass
class Run:
    manifest: Mapping[str, Any]
    answers: dict[str, Answer] = field(default_factory=dict)  # Question.id -> answer
    repeats: dict[str, Answer] = field(default_factory=dict)  # case -> the answer to the repeated question
    lost: dict[str, int] = field(default_factory=dict)  # Question.id -> attempts that do not count
    verdicts: dict[tuple[str, str], Verdict] = field(default_factory=dict)  # (case, change) -> verdict
    live: dict[str, LiveRun] = field(default_factory=dict)  # Question.id -> live run
    planted: list[LiveRun] = field(default_factory=list)
    planted_runs: dict[str, dict[str, int]] = field(default_factory=dict)  # name -> results, nothing_planted
    adr13: dict[str, bool] | None = None  # Question.id -> passes every check of ADR-0013; None: no file


def check_settings(question: Question, doc: Mapping[str, Any], config: Mapping[str, Any]) -> None:
    """The file answers the planned question, with the planned settings. A mislabelled answer would count for
    the wrong mode."""
    mode, settings, sampling = config["modes"][question.mode], doc["settings"], config["sampling"]
    lists = mode["answer"] == "list"
    wanted = {"mode": mode["answer"], "evidence": mode["evidence"], "seed": question.seed, "model": None}
    if lists:
        wanted["by"] = mode["picker"]
    if question.model:
        wanted["model"] = config["models"][question.model]["name"]
        wanted["temperature"] = sampling["temperature"]
        wanted["max_tokens"] = sampling["max_tokens"][mode["answer"]]
        wanted |= {"none": sampling["none"]} if lists else {"second_try": sampling["second_try"]}
    wrong = {k: settings.get(k) for k, v in wanted.items() if settings.get(k) != v}
    if wrong:
        raise ValueError(f"{question.id}: the file has {wrong}, the plan has {wanted}")


def load_run(run_dir: Path, config: Mapping[str, Any]) -> Run:
    run = Run(read_json(run_dir / "manifest.json"))
    for question in questions(config):
        if question.live:
            path = run_dir / "live" / question.request / f"{question.case}-s{question.seed}.json"
            if path.is_file():
                live = parse_live(read_json(path))
                if (live.case, live.seed) != (question.case, question.seed):
                    raise ValueError(f"{question.id}: the file is about {live.case}, seed {live.seed}")
                run.live[question.id] = live
            continue
        path = run_dir / "answers" / f"{question.id}.json"
        if path.is_file():
            doc = read_json(path)
            check_settings(question, doc, config)
            run.answers[question.id] = parse_answer(doc)
        again = len(list(path.parent.glob(f"{path.stem}.lost-*.json")))
        again += len(list(path.parent.glob(f"{path.stem}.interrupted-*.audit.jsonl")))
        if again:
            run.lost[question.id] = again
    repeat = config["repeat"]
    for path in sorted(
        (run_dir / "answers" / repeat["id"]).glob(f"*/{repeat['mode']}-s{repeat['seed']}.json")
    ):
        run.repeats[path.parent.name] = parse_answer(read_json(path))
    found: dict[tuple[str, str], list[SandboxRun]] = {}
    for path in sorted((run_dir / "verdicts").glob("*/*.json")):
        sandbox = parse_verdict(path.stem, read_json(path))
        if sandbox.change is not None:
            found.setdefault((path.parent.name, sandbox.change), []).append(sandbox)
    run.verdicts = {key: Verdict(tuple(runs)) for key, runs in found.items()}
    planted = sorted(p for p in (run_dir / "planted").glob("*.json") if ".failed-" not in p.name)
    run.planted = [parse_live(read_json(p)) for p in planted]
    for path in sorted((run_dir / "planted").glob("*.json")):
        name, _, failed = path.stem.partition(".failed-")
        counted = run.planted_runs.setdefault(
            name.rpartition("-")[0].rpartition("-")[0], {"results": 0, "nothing_planted": 0}
        )
        counted["nothing_planted" if failed else "results"] += 1
    checks = run_dir / "adr13-checks.jsonl"
    if checks.is_file():
        rows = [json.loads(line) for line in checks.read_text(encoding="utf-8").splitlines() if line.strip()]
        run.adr13 = {row["answer"]: bool(row["passes"]) for row in rows}
    return run


def asked_dir(run_dir: Path, case: str) -> Path:
    """What the first live run of a case asked about: `question.json`, `snapshot/` and `incident.json`."""
    return run_dir / "live" / "asked" / case


def question_text(run_dir: Path, question_id: str) -> str | None:
    """The question as it was sent (redacted), from the audit file beside the answer."""
    path = run_dir / "answers" / f"{question_id}.audit.jsonl"
    if not path.is_file():
        return None
    calls = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    text = calls[-1].get("prompt_redacted") if calls else None
    return text if isinstance(text, str) or text is None else json.dumps(text, indent=1, ensure_ascii=False)
