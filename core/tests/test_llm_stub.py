"""The stand-in provider (`testbed/llm-stub/server.py`) answers the S14 bad-image incident pack.

It is not a model: a fixed rule over the pack core sends. These tests feed it the exact `incident.v1`
messages core renders for S14 and run its answer through core's own checks, so the kind demo of
"Explain with AI" exercises the real path: the answer cites the change record, names the change id
for a rollback (core computes the patch) and is labelled as the stand-in everywhere it is shown.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import ModuleType
from typing import Any

from analysisfixtures import S14_CHANGE_ID, s14_inputs, s14_world
from kubepulse.incidents import Incident
from kubepulse.remediation.incident import AnalysisConfig, check_answer, prepare
from kubepulse.remediation.validate import ChainConfig

SERVER = Path(__file__).resolve().parents[2] / "testbed" / "llm-stub" / "server.py"
LABEL = "[Stand-in provider, not an AI model]"


def stub() -> ModuleType:
    spec = importlib.util.spec_from_file_location("kubepulse_llm_stub", SERVER)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def messages(**overrides: Any) -> tuple[Any, list[dict[str, Any]]]:
    prepared = prepare(s14_inputs(**overrides), AnalysisConfig())
    return prepared, [dict(m) for m in prepared.messages]


def test_the_stub_explains_the_s14_bad_image_pack() -> None:
    server = stub()
    prepared, sent = messages()
    answer = server.explain(sent)
    assert answer["insufficient_context"] is False
    assert answer["probable_cause"].startswith(LABEL)
    assert answer["citations"][:2] == ["I1", "C1"]
    assert {"S1", "E1"} <= set(answer["citations"])
    rollback, manual = answer["actions"]
    assert (rollback["kind"], rollback["change_id"], rollback["patch"]) == ("rollback", S14_CHANGE_ID, None)
    assert all(a["description"].startswith(LABEL) for a in answer["actions"])
    assert manual["kind"] == "manual"
    # Core's checks accept it, and the rollback core computes validates.
    checked = check_answer(json.dumps(answer), prepared, ChainConfig())
    assert checked.outcome == "ok", checked.checks
    kept = checked.body["actions"]
    assert kept[0]["patch_source"] == "computed"
    assert kept[0]["validation"]["valid"] is True
    assert (checked.body["dropped_actions"], checked.body["flags"]) == ([], [])


def test_the_stub_declines_everything_else() -> None:
    server = stub()
    world = s14_world()
    crash = Incident.from_dict({**world["incident"].to_dict(), "type": "crash_loop"})
    prepared, sent = messages(world=world, incident=crash)
    answer = server.explain(sent)
    assert answer["insufficient_context"] is True
    assert answer["probable_cause"].startswith(LABEL)
    assert check_answer(json.dumps(answer), prepared, ChainConfig()).outcome == "insufficient_context"
    _, without_change = messages(changes=[])
    assert server.explain(without_change)["insufficient_context"] is True


def test_the_stub_still_answers_remediation_prompts_as_before() -> None:
    server = stub()
    remediation = [
        {"role": "user", "content": '<item id="F1" kind="finding" source="finding f_1">\nkb_id: x\n</item>'}
    ]
    answer = server.suggest(remediation)
    assert answer["status"] == "insufficient_context"
    assert answer["summary"].startswith(LABEL)
    assert server.MODEL == "kubepulse-llm-stub-not-a-model"
