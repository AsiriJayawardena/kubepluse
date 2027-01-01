"""Log patterns from before a restart in the questions to a model (ADR-0014): an app that crashes, its
logs, and every question of the development cases as one hash each.

`data/remediation/questions-before-logs.json` holds those hashes as they were at 9b12e54, before any
question could contain log text. They change only with a new prompt version, on purpose.
"""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import hashlib
import json
import re
from collections.abc import Callable, Iterator, Mapping, Sequence
from typing import Any, Final

from analysisfixtures import s14_answer, s14_inputs
from fixfixtures import (
    Answers,
    World,
    container_of,
    edited,
    incident,
    key_of,
    memory_node,
    prepare_case,
    rollout,
    s1,
    s5,
    s7,
    s8,
    s14,
    template_hash,
    world,
)
from incidentfixtures import REGISTRY, deployment, pod, record, ts
from kubepulse.fixes.choose import NONE_WAYS, ChooseConfig, Prepared
from kubepulse.fixes.command import Calls, Options, StoredIncident, remediate, stored_incident
from kubepulse.incidents.model import LastLog
from kubepulse.remediation.engine import EngineConfig, build
from kubepulse.remediation.incident import AnalysisConfig, IncidentPackInputs, PreparedAnalysis, prepare
from kubepulse.remediation.pack import EVIDENCE_LEVELS
from kubepulse.remediation.prompt import PROMPTS_DIR, load_prompt
from kubepulse.snapshot.formats import canonical_json
from upgradefixtures import s2_cronjob, s3, s6, s11

from conftest import DATA_DIR

BEFORE: Final = DATA_DIR / "remediation" / "questions-before-logs.json"
FROZEN_FILES: Final = (
    "again.v1.md",
    "choose.v1.md",
    "incident.v1.md",
    "incident.v1.schema.json",
    "remediate.v1.md",
    "remediate.v1.schema.json",
)
POD: Final = "/Pod/shop/checkout-5c9d7-abcde"
REASON: Final = "password authentication failed for user <*>"


def log(
    *lines: str | tuple[str, str], pod: str = POD, container: str = "web", t: float = 40
) -> dict[str, Any]:
    """One entry of `last_logs`. A line is a text, or a level and a text."""
    pairs = [("unknown", line) if isinstance(line, str) else line for line in lines]
    return {
        "pod": pod,
        "container": container,
        "at": ts(t),
        "lines": [{"level": level, "text": text} for level, text in pairs],
    }


def crash_log(**more: Any) -> dict[str, Any]:
    return log(("info", "starting checkout <NUM>"), ("error", REASON), "shutting down", **more)


def long_logs() -> list[dict[str, Any]]:
    """The most an incident keeps: five entries of three lines at 256 characters."""
    return [
        log(
            *(f"{number}{line} " + "x<item " * 50 for line in range(3)), t=90 - number, container=f"c{number}"
        )
        for number in range(5)
    ]


def crash(*logs: Mapping[str, Any]) -> World:
    """An app that stops at every start since its new version. Only its log says why."""
    old = deployment("checkout", "shop", image=f"{REGISTRY}/checkout:v1", replicas=2, available=0)
    new = edited(old, lambda d: container_of(d).update(image=f"{REGISTRY}/checkout:v2"))
    change = record("update", old, new)
    failing = pod(
        POD.rpartition("/")[2],
        namespace="shop",
        owner="checkout",
        template_hash=template_hash(new),
        image=f"{REGISTRY}/checkout:v2",
        ready=False,
        waiting=("CrashLoopBackOff", "back-off 40s restarting failed container=web"),
        last=("Error", 1, ts(35)),
        restarts=3,
    )
    document = incident(
        "crash_loop",
        key_of(new),
        cause=change,
        linked=[change],
        affected={"pods": 1, "nodes": ["worker"], "pod_keys": [POD], "workloads": []},
        triggers=[{"kind": "reason", "ref": f"{POD}#web:CrashLoopBackOff", "ts": ts(30)}],
    )
    document["likely_cause"] = (
        f"The app exits at start. Likely trigger: change {change.id} at {ts(10)} by kubectl-patch"
    )
    return with_logs(
        world(document, [change], *rollout(old, new, ready=[0, 0]), failing, memory_node()), *logs
    )


def with_logs(case: World, *logs: Mapping[str, Any]) -> World:
    """The same incident with these logs. Without any, the field is left out, as before ADR-0014."""
    document = {k: v for k, v in case.incident.items() if k != "last_logs"}
    if logs:
        document["last_logs"] = copy.deepcopy(list(logs))
    return World(document, case.changes, case.objects)


def stored(case: World) -> StoredIncident:
    """The incident as `kubepulse remediate` reads it from a file."""
    return stored_incident({**case.incident, "changes": case.changes}, case.snapshot)


def analysis_inputs(case: World) -> IncidentPackInputs:
    return stored(case).pack_inputs()


def analysis(case: World, **config: Any) -> PreparedAnalysis:
    return prepare(analysis_inputs(case), AnalysisConfig(**config))


# ---------------------------------------------------------------- every question as a hash

INCIDENTS: Final[Mapping[str, Callable[[], World]]] = {
    "S5": s5,
    "S7": s7,
    "S8": s8,
    "S14": s14,
    "crash": crash,
}
FINDINGS: Final = {"S1": s1, "S2": s2_cronjob, "S3": s3, "S6": s6, "S11": s11}


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def _asked(prepared: Prepared) -> Iterator[Any]:
    questions = [prepared.pick(), prepared.cause(), *(prepared.judge(c.id) for c in prepared.plan.candidates)]
    for question in questions:
        yield [list(question.messages), question.schema]


def questions(
    logs: Sequence[Mapping[str, Any]] = (), *, switch: Mapping[str, Any] | None = None
) -> dict[str, str]:
    """A hash of every question about the development cases, over every evidence level and every way to ask.
    `logs` go into each incident, and `switch` into the configuration of each question."""
    more = dict(switch or {})
    out = {f"file {name}": digest((PROMPTS_DIR / name).read_text("utf-8")) for name in FROZEN_FILES}
    picks = [ChooseConfig(level=level, none=none, **more) for level in EVIDENCE_LEVELS for none in NONE_WAYS]
    for name, make in FINDINGS.items():
        case = make()
        if name != "S2":  # there is nothing to pick from
            out[f"pick {name}"] = digest([list(_asked(prepare_case(case, config))) for config in picks])
        levels = [EngineConfig(level=level) for level in EVIDENCE_LEVELS]
        out[f"suggestion {name}"] = digest(
            [
                build(case.finding, case.entry, case.snapshot, grounded=True, config=config)[2]
                for config in levels
            ]
        )
    analyses = [AnalysisConfig(level=level, **more) for level in EVIDENCE_LEVELS]
    for name, make_incident in INCIDENTS.items():
        found = with_logs(make_incident(), *logs)
        out[f"pick {name}"] = digest([list(_asked(found.prepare(config))) for config in picks])
        inputs = analysis_inputs(found)
        out[f"analysis {name}"] = digest([_sent(prepare(inputs, config)) for config in analyses])
    live = s14_inputs()
    held = tuple(entry for raw in logs if (entry := LastLog.from_dict(raw)) is not None)
    live = dataclasses.replace(live, incident=dataclasses.replace(live.incident, last_logs=held))
    out["analysis S14 as core asks"] = digest([_sent(prepare(live, config)) for config in analyses])
    return out


def _sent(prepared: PreparedAnalysis) -> Any:
    return [prepared.messages, load_prompt(prepared.pack.prompt_version).schema]


def documents() -> dict[str, str]:
    """A hash of what `kubepulse remediate` writes for incidents without logs. Times, ids and the version are
    left out."""
    out = {}
    for name, make in INCIDENTS.items():
        for mode, answer in (
            ("list", {"reason": "It fits.", "choice": "none", "citations": ["I1"]}),
            ("text", s14_answer("c_0000000000000000")),
        ):
            options = Options(mode=mode)  # type: ignore[arg-type]
            document = asyncio.run(remediate(stored(make()), options, Answers(answer), Calls()))
            text = re.sub(r'"[ac]_[0-9a-f]{16}"', '"id"', json.dumps(_steady(document), sort_keys=True))
            out[f"remediate {mode} {name}"] = digest(text)
    return out


def _steady(value: Any) -> Any:
    changing = ("started_at", "completed_at", "created_at", "code_ms", "kubepulse_version")
    if isinstance(value, Mapping):
        return {k: _steady(v) for k, v in value.items() if k not in changing}
    return [_steady(v) for v in value] if isinstance(value, list) else value
