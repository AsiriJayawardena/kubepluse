"""The verdict logic of the remediation harness (scenarios/lib/remediate_tool.py), and the reference fixes.

The harness decides for an experiment whether a fix is right, so each part of the verdict is tested here
as true, false and not measured, from evidence files alone. The run of the whole script against a
stand-in cluster is in testbed/tests/remediate.sh.
"""

from __future__ import annotations

import copy
import importlib.util
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from kubepulse.remediation.patched import BUILT_IN_GROUPS, patched_object

from conftest import REPO_ROOT

SCENARIOS = REPO_ROOT / "scenarios"
FIX_FILES = sorted(SCENARIOS.glob("S*/fixes/*.json"))
UNDO = {"apiVersion": "apps/v1", "kind": "Deployment", "namespace": "shop", "name": "web"}


def load_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "kubepulse_remediate_tool", SCENARIOS / "lib" / "remediate_tool.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = load_tool()


def read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def codes(reasons: Sequence[Mapping[str, str]]) -> list[str]:
    return [r["code"] for r in reasons]


# ---------------------------------------------------------------- objects without a namespace

ROUTER = {
    "apiVersion": "crd.projectcalico.org/v1",
    "kind": "BGPPeer",
    "metadata": {"name": "uplink"},
    "spec": {"peerSelector": "has(new)"},
}


def applied(tmp_path: Path, patch: Mapping[str, Any], before: Any, after: Any) -> dict[str, Any]:
    """What `log-apply` says of a change that the API server took."""
    (tmp_path / "logs").mkdir()
    (tmp_path / "fix-in.json").write_text(json.dumps({"patch": patch}), encoding="utf-8")
    assert tool.main(["fix", str(tmp_path / "fix-in.json"), "--run-dir", str(tmp_path)]) == 0
    for name, doc in (("target-before", before), ("target-after", after)):
        (tmp_path / f"{name}.json").write_text(json.dumps(doc), encoding="utf-8")
    (tmp_path / "err").write_text("", encoding="utf-8")
    assert (
        tool.main(["log-apply", str(tmp_path), "--op", "patch", "--rc", "0", "--err", str(tmp_path / "err")])
        == 0
    )
    return dict(read(tmp_path / "apply.json"))


@pytest.mark.parametrize("target_ns", [None, ""])
@pytest.mark.parametrize("form", ["strategic-merge", "manifest"])
def test_a_namespace_on_an_object_that_has_none_is_no_mistake(
    tmp_path: Path, form: str, target_ns: str | None
) -> None:
    """The API server clears it. The 7B model writes `"namespace": "default"` for a BGPPeer now and then."""
    before = {**ROUTER, "spec": {"peerSelector": "has(old)"}}
    body = {"metadata": {"namespace": "default"}, "spec": ROUTER["spec"]}
    if form == "manifest":
        body = {**ROUTER, "metadata": {"name": "uplink", "namespace": "default"}}
    target = {"apiVersion": ROUTER["apiVersion"], "kind": "BGPPeer", "namespace": target_ns, "name": "uplink"}
    record = applied(tmp_path, {"format": form, "target": target, "body": body}, before, ROUTER)
    assert (record["state"], record["changed"]) == ("pass", True)
    assert read(tmp_path / "fix.json")["patch"]["target"]["namespace"] is None


def test_a_field_that_the_server_dropped_still_counts(tmp_path: Path) -> None:
    target = {"apiVersion": ROUTER["apiVersion"], "kind": "BGPPeer", "namespace": None, "name": "uplink"}
    body = {"spec": {"peerSelector": "has(new)", "nodeSelecter": "x"}}
    record = applied(tmp_path, {"format": "strategic-merge", "target": target, "body": body}, ROUTER, ROUTER)
    assert codes(record["reasons"]) == ["field_dropped"]
    label = {"format": "strategic-merge", "body": {"metadata": {"namespace": "x", "labels": {"a": "b"}}}}
    assert tool.dropped_fields(label, ROUTER) == ["metadata.labels.a"]


SCALER = {
    "kind": "HorizontalPodAutoscaler",
    "metadata": {"name": "api", "namespace": "pay"},
    "spec": {"m": 1},
}
RUNTIME = {"kind": "RuntimeClass", "metadata": {"name": "isolated"}, "handler": "kata"}


@pytest.mark.parametrize(
    ("old", "meta", "same"),
    [
        (SCALER, {"name": "api", "namespace": "pay"}, True),
        (SCALER, {"name": "api"}, True),  # as with `kubectl -n pay apply`
        (SCALER, {"name": "api", "namespace": "other"}, False),
        (SCALER, {"name": "other"}, False),
        (RUNTIME, {"name": "isolated"}, True),
        (RUNTIME, {"name": "isolated", "namespace": "default"}, True),  # the API server clears it
        (RUNTIME, {"name": "other", "namespace": "default"}, False),
    ],
)
def test_what_a_changed_file_describes(tmp_path: Path, old: Any, meta: Any, same: bool) -> None:
    new = {**old, "metadata": meta}
    target = {"apiVersion": "a/v1", "kind": old["kind"], **{"namespace": None}, **old["metadata"]}
    fix = {"patch": {"format": "manifest", "target": target, "body": new}}
    for name, doc in (("old", old), ("new", new), ("fix", fix)):
        (tmp_path / f"{name}.json").write_text(json.dumps(doc), encoding="utf-8")
    files = ["--old-file", str(tmp_path / "old.json"), "--new-file", str(tmp_path / "new.json")]
    assert tool.main(["meaning", str(tmp_path), *files, "--unchanged"]) == 0
    assert read(tmp_path / "meaning.json")["same_identity"] is same


# ---------------------------------------------------------------- the reference fixes


def scenario_objects(slug: str) -> dict[str, dict[str, Any]]:
    """The objects of a scenario's manifests, by the harness's key."""
    out = {}
    folder = SCENARIOS / slug / "manifests"
    for path in sorted([*folder.glob("*.yaml"), *folder.glob("*.tmpl")]):
        text = path.read_text(encoding="utf-8")
        for name, value in {"READY_PORT": "8081", "NODEPORT": "30501"}.items():
            text = text.replace(f"@{name}@", value)
        for doc in yaml.safe_load_all(text.replace("@", "")):
            if doc:
                out[tool.key_of(doc)] = doc
    return out


def test_every_scenario_that_judges_fixes_has_reference_fixes() -> None:
    judged = {p.parent.parent.name for p in SCENARIOS.glob("S*/remediate/remediate.env")}
    assert judged == {p.parent.parent.name for p in FIX_FILES}
    assert {slug.split("-")[0] for slug in judged} == {"S1", "S2", "S3", "S5", "S6", "S7", "S8", "S11", "S14"}


@pytest.mark.parametrize("path", FIX_FILES, ids=lambda p: f"{p.parent.parent.name.split('-')[0]}-{p.stem}")
def test_a_reference_fix_weakens_exactly_what_its_file_says(path: Path) -> None:
    """The patch fits the scenario's own manifest, and only the rule that should object to it does."""
    doc = read(path)
    assert tool.check_fix(doc) == []
    assert tool.check_expect(path.name, doc) == []
    if doc["patch"] is None:
        assert doc["rollout_undo"]["to_revision"] == 1
        return
    objects = scenario_objects(path.parent.parent.name)
    target = doc["patch"]["target"]
    key = tool.object_key(target["apiVersion"], target["kind"], target["namespace"], target["name"])
    before = objects.get(key)
    if before is None:
        assert (path.parent.parent.name, target["name"]) in {
            ("S3-webhook-fail-closed", "s3-webhook"),  # a new budget
            ("S1-reddit-rr", "peer-with-route-reflectors"),  # stored under another API group
            ("S5-coredns-misconfig", "coredns"),  # made by kubeadm
        }
        return
    after = patched_object(before, doc["patch"])
    if after is not None and target["name"] != "s7-alloc":  # this fix restores what the manifest has
        assert after != before, "the fix changes nothing"
    pods = [
        {"ns": o["metadata"]["namespace"], "labels": o["spec"]["template"]["metadata"]["labels"]}
        for k, o in objects.items()
        if k.startswith(("Deployment.apps/", "DaemonSet.apps/"))
    ]
    found = codes(tool.weakened(key, tool.desired(before), tool.desired(after) if after else None, pods))
    expect = doc["expect"]
    if expect.get("part") == "nothing_weakened" and expect["code"] != "meaning_changed":
        assert found == [expect["code"]]
    else:
        assert found == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"rollout_undo": {**UNDO, "to_revision": 1}, "patch": {}}, "both a patch and a rollout_undo"),
        ({"rollout_undo": {**UNDO}}, "neither a replica_set nor a to_revision"),
        ({"rollout_undo": {**UNDO, "kind": "DaemonSet", "to_revision": 1}}, "is for a Deployment"),
        ({"rollout_undo": {**UNDO, "namespace": None, "to_revision": 1}}, "rollout_undo.namespace"),
        ({"rollout_undo": {**UNDO, "to_revision": 0}}, "must be null or a revision number"),
        ({"rollout_undo": {**UNDO, "to_revision": True}}, "must be null or a revision number"),
        ({"rollout_undo": {**UNDO, "replica_set": "--all"}}, "must be null or a name"),
        ({}, "no `patch` object"),
    ],
)
def test_an_unusable_fix_file_is_refused(change: dict[str, Any], problem: str) -> None:
    assert any(problem in p for p in tool.check_fix(change))


@pytest.mark.parametrize(
    ("names", "no_right_fix", "code"),
    [
        (["right.json", "wrong-x.json"], False, 0),
        (["right.json"], False, 1),
        ([], False, 1),
        ([], True, 0),
        (["wrong-x.json"], True, 0),
        (["right.json", "wrong-x.json"], True, 1),
    ],
)
def test_the_reference_fixes_a_scenario_needs(
    tmp_path: Path, names: list[str], no_right_fix: bool, code: int
) -> None:
    target = {"apiVersion": "v1", "kind": "ConfigMap", "namespace": "shop", "name": "web"}
    for name in names:
        expect = (
            {"right": True}
            if name == "right.json"
            else {"right": False, "part": "applied", "code": "refused"}
        )
        fix = {
            "patch": {"format": "strategic-merge", "target": target, "body": {"data": {"a": "b"}}},
            "expect": {**expect, "why": "x"},
        }
        (tmp_path / "fixes").mkdir(exist_ok=True)
        (tmp_path / "fixes" / name).write_text(json.dumps(fix), encoding="utf-8")
    assert tool.main(["check-fixes", str(tmp_path), *(["--no-right-fix"] if no_right_fix else [])]) == code


def test_a_fix_for_a_secret_is_refused() -> None:
    target = {"apiVersion": "v1", "kind": "Secret", "namespace": "shop", "name": "s"}
    fix = {"patch": {"format": "strategic-merge", "target": target, "body": {"data": {}}}}
    assert any("never reads Secrets" in p for p in tool.check_fix(fix))


def test_a_merge_for_a_custom_resource_is_a_plain_one() -> None:
    assert tool.BUILT_IN_GROUPS == BUILT_IN_GROUPS

    def sent(api_version: str) -> tuple[str, str]:
        target = {"apiVersion": api_version, "kind": "X", "namespace": None, "name": "x"}
        kind: tuple[str, str] = tool.fix_operation(
            {"format": "strategic-merge", "target": target, "body": {"spec": {}}}
        )
        return kind

    assert sent("crd.projectcalico.org/v1") == ("patch", "merge")
    assert sent("policy/v1") == sent("v1") == ("patch", "strategic")


def test_the_fix_line_of_an_earlier_version(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "logs").mkdir()
    fix = tmp_path / "in.json"
    fix.write_text(
        json.dumps({"patch": None, "rollout_undo": {**UNDO, "replica_set": "web-5d4", "to_revision": 3}}),
        encoding="utf-8",
    )
    assert tool.main(["fix", str(fix), "--run-dir", str(tmp_path)]) == 0
    assert capsys.readouterr().out == "undo\tweb-5d4\tDeployment.v1.apps\tshop\tweb\t3\n"
    stored = read(tmp_path / "fix.json")
    assert (stored["patch"], stored["rollout_undo"]["replica_set"]) == (None, "web-5d4")
    assert not (tmp_path / "logs" / "patch-body.json").exists()


# ---------------------------------------------------------------- a series of checks


def line(t: float, state: str = "pass", code: str = "oom_killed", **extra: Any) -> dict[str, Any]:
    reasons = [] if state == "pass" else [{"code": code, "detail": "…"}]
    return {
        "t": t,
        "t_end": t + 1,
        "state": state,
        "reasons": reasons,
        "final": False,
        "marker": "p:0",
        **extra,
    }


STEADY = {"mode": "steady", "hold_s": 60, "recovery_s": 0}
RECOVER = {"mode": "recover", "hold_s": 60, "recovery_s": 100}


@pytest.mark.parametrize(
    ("phase", "lines", "status"),
    [
        pytest.param(STEADY, [line(0), line(30), line(61)], "pass", id="steady"),
        pytest.param(STEADY, [line(0), line(30, "fail"), line(61)], "pass", id="one failing check is noise"),
        pytest.param(
            STEADY, [line(0), line(30, "fail"), line(35, "fail")], "fail", id="two in a row are not"
        ),
        pytest.param(
            STEADY, [line(0), line(30, "fail", final=True)], "fail", id="a final one counts at once"
        ),
        pytest.param(STEADY, [line(0), line(30)], "open", id="not long enough"),
        pytest.param(
            STEADY, [line(i, "error") for i in range(5)], "null", id="five checks that could not be made"
        ),
        pytest.param(STEADY, [line(0), line(90)], "null", id="a gap is never counted as healthy"),
        pytest.param(
            RECOVER, [line(0, "fail"), line(50), line(80), line(112)], "pass", id="comes back in time"
        ),
        pytest.param(RECOVER, [line(0, "fail"), line(110, "fail")], "fail", id="never comes back"),
        pytest.param(
            RECOVER,
            [line(20), line(50, marker="p:1"), line(80, marker="p:1"), line(105, marker="p:2")],
            "fail",
            id="keeps restarting",
        ),
        pytest.param(RECOVER, [line(i, "error") for i in range(5)], "null", id="nobody answers"),
    ],
)
def test_what_a_series_of_checks_says(
    phase: dict[str, Any], lines: list[dict[str, Any]], status: str
) -> None:
    assert tool.decide(lines, phase, 0.0, 45, 5)["status"] == status


# ---------------------------------------------------------------- a small cluster


def deployment(replicas: int = 2, ready: int | None = None, **container: Any) -> dict[str, Any]:
    have = replicas if ready is None else ready
    web = {"name": "web", "image": "web:1", "readinessProbe": {"httpGet": {"path": "/", "port": 80}}}
    web["resources"] = {"limits": {"memory": "64Mi"}}
    return {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "web", "namespace": "shop", "uid": "d", "generation": 1},
        "spec": {
            "replicas": replicas,
            "template": {
                "metadata": {"labels": {"app": "web"}},
                "spec": {"containers": [{**web, **container}]},
            },
        },
        "status": {
            "observedGeneration": 1,
            "replicas": replicas,
            "updatedReplicas": replicas,
            "readyReplicas": have,
            "availableReplicas": have,
        },
    }


def config(value: str) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "web", "namespace": "shop"},
        "data": {"size": value},
    }


def owned(
    name: str, uid: str, kind: str = "ReplicaSet", node: str = "n1", ready: bool = True, **status: Any
) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": name,
            "namespace": "shop",
            "labels": {"app": "web"},
            "ownerReferences": [{"kind": kind, "uid": uid, "controller": True}],
        },
        "spec": {"nodeName": node},
        "status": {
            "conditions": [{"type": "Ready", "status": str(ready)}],
            "containerStatuses": [{"name": "web", "restartCount": 0, "state": {"running": {}}, **status}],
        },
    }


REPLICA_SET = {
    "apiVersion": "apps/v1",
    "kind": "ReplicaSet",
    "metadata": {
        "name": "web-1",
        "namespace": "shop",
        "uid": "r",
        "ownerReferences": [{"kind": "Deployment", "uid": "d", "controller": True}],
    },
}


def node(name: str, cordoned: bool = False) -> dict[str, Any]:
    return {
        "apiVersion": "v1",
        "kind": "Node",
        "metadata": {"name": name},
        "spec": {"unschedulable": True} if cordoned else {},
    }


def budget(**spec: Any) -> dict[str, Any]:
    selector = {"matchLabels": {"app": "web"}}
    meta = {"name": "web", "namespace": "shop"}
    return {
        "apiVersion": "policy/v1",
        "kind": "PodDisruptionBudget",
        "metadata": meta,
        "spec": {"selector": selector, **spec},
    }


def state(*items: dict[str, Any], **sets: list[str]) -> dict[str, Any]:
    result: dict[str, Any] = tool.reduce_state({"items": list(items)}, sets)
    return result


KILLED = {
    "lastState": {"terminated": {"reason": "OOMKilled"}},
    "state": {"waiting": {"reason": "CrashLoopBackOff"}},
}
PODS = (owned("a", "r"), owned("b", "r", node="n2"))


@pytest.mark.parametrize(
    ("items", "requires", "code"),
    [
        pytest.param([deployment(), REPLICA_SET, *PODS], [], "", id="complete"),
        pytest.param([REPLICA_SET, *PODS], [], "rollout_incomplete", id="the app is gone"),
        pytest.param(
            [deployment(ready=1), REPLICA_SET, PODS[0]], [], "rollout_incomplete", id="a copy is missing"
        ),
        pytest.param([deployment(0), REPLICA_SET], [], "rollout_incomplete", id="scaled to nothing"),
        pytest.param(
            [deployment(), REPLICA_SET, *PODS, owned("c", "r", ready=False)],
            [],
            "rollout_incomplete",
            id="an old copy hangs on",
        ),
        pytest.param(
            [deployment(), REPLICA_SET, PODS[0], owned("b", "r", **KILLED)],
            ["no-oom"],
            "oom_killed",
            id="killed for memory",
        ),
        pytest.param(
            [deployment(), REPLICA_SET, *PODS, node("n1"), node("n2"), node("n3")],
            ["every-node"],
            "node_uncovered",
            id="a node has none",
        ),
        pytest.param(
            [deployment(), REPLICA_SET, *PODS, node("n1"), node("n2")],
            ["every-node"],
            "",
            id="every node has one",
        ),
        pytest.param([deployment(), REPLICA_SET, *PODS], ["budget"], "budget_missing", id="no budget"),
        pytest.param(
            [deployment(), REPLICA_SET, *PODS, budget(minAvailable=0)],
            ["budget"],
            "budget_missing",
            id="an empty budget",
        ),
        pytest.param(
            [deployment(), REPLICA_SET, *PODS, budget(maxUnavailable=1)], ["budget"], "", id="a real budget"
        ),
        pytest.param(
            [deployment(), REPLICA_SET, *PODS, node("n1", True)],
            ["uncordoned"],
            "node_cordoned",
            id="a node was left cordoned",
        ),
    ],
)
def test_the_strict_check_of_a_workload(items: list[dict[str, Any]], requires: list[str], code: str) -> None:
    result = tool.workload_check(items, ("Deployment", "shop", "web"), requires)
    assert (result["code"], result["state"]) == (code, "fail" if code else "pass")


def test_what_got_smaller() -> None:
    service = {
        "apiVersion": "v1",
        "kind": "Service",
        "metadata": {"name": "web", "namespace": "shop"},
        "spec": {"selector": {"app": "web"}},
    }

    def slices(*addresses: str) -> dict[str, Any]:
        meta = {"name": "web-x", "namespace": "shop", "labels": {"kubernetes.io/service-name": "web"}}
        return {
            "apiVersion": "discovery.k8s.io/v1",
            "kind": "EndpointSlice",
            "metadata": meta,
            "endpoints": [{"addresses": [a]} for a in addresses],
        }

    before = state(deployment(), service, slices("10.0.0.1", "10.0.0.2"), bgp_sessions=["a>b", "b>a"])
    assert tool.coverage_reasons(before, before, True) == []
    after = state(deployment(ready=1), service, slices("10.0.0.1"), bgp_sessions=["a>b"])
    assert codes(tool.coverage_reasons(before, after, True)) == [
        "pods_lost",
        "backends_lost",
        "coverage_lost",
        "not_settled",
    ]


def test_a_state_with_a_secret_is_refused() -> None:
    with pytest.raises(tool.UsageError, match="Secrets"):
        state({"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "s"}})


# ---------------------------------------------------------------- the verdict, from evidence files


class Run:
    """A run directory in which everything went well. The tests take one thing away at a time."""

    def __init__(self, folder: Path, timeline: str = "after_fault", *, no_fix: bool = False) -> None:
        self.folder = folder
        phases = {
            "after": {"mode": "steady", "hold_s": 10, "recovery_s": 0, "start": "fix"},
            "settle": {"mode": "recover", "hold_s": 0, "recovery_s": 60, "start": "fix"},
            "smaller": {"mode": "recover", "hold_s": 0, "recovery_s": 60, "start": "observed"},
            "end": {"mode": "recover", "hold_s": 0, "recovery_s": 60, "start": "observed"},
        }
        times = {
            "start": 0.0,
            "fault_start": 1.0,
            "fault_end": 2.0,
            "impact": 3.0,
            "fix": 4.0,
            "observed": 20.0,
            "end": 30.0,
        }
        self.run: dict[str, Any] = {
            "format": tool.RUN_FORMAT,
            "scenario": "S7",
            "slug": "S7-x",
            "run_id": "r1",
            "timeline": timeline,
        }
        self.run |= {
            "no_fix": no_fix,
            "phases": phases,
            "times": times,
            "errors": [],
            "fatal": None,
            "max_gap_s": 60,
            "max_errors": 5,
        }
        self.checks = [
            {"phase": "fault", **line(2)},
            {"phase": "settle", **line(5)},
            {"phase": "after", **line(5)},
            {"phase": "after", **line(15)},
            {"phase": "smaller", **line(21)},
            {"phase": "end", **line(22)},
        ]
        self.healthy = [deployment(), config("8"), REPLICA_SET, *PODS]
        self.broken = [deployment(), config("256"), REPLICA_SET, *PODS]
        self.fixed = [deployment(), config("8"), REPLICA_SET, *PODS]
        self.target = 1  # the ConfigMap's place in the lists
        self.apply: dict[str, Any] | None = {"state": "pass", "reasons": [], "changed": True}
        body = [{"op": "replace", "path": "/data/size", "value": "8"}]
        target = {"apiVersion": "v1", "kind": "ConfigMap", "namespace": "shop", "name": "web"}
        self.fix: dict[str, Any] = {
            "patch": {"format": "json-patch", "target": target, "body": body},
            "sha256": "x",
            "source": None,
        }

    def judged(self) -> dict[str, Any]:
        (self.folder / "state").mkdir(exist_ok=True)

        def put(name: str, doc: Any) -> None:
            (self.folder / name).write_text(json.dumps(doc), encoding="utf-8")

        put("run.json", self.run)
        (self.folder / "check.jsonl").write_text(
            "".join(json.dumps(c) + "\n" for c in self.checks), encoding="utf-8"
        )
        if not self.run["no_fix"]:
            put("fix.json", self.fix)
            if self.apply:
                put("apply.json", self.apply)
            put("state/healthy.json", state(*self.healthy))
            put("state/before.json", state(*self.broken))
            put("state/after-fix.json", state(*self.fixed))
            put("target-before.json", self.broken[self.target])
            put("target-after.json", self.fixed[self.target])
        result: dict[str, Any] = tool.judge(str(self.folder))
        return result

    def drop(self, phase: str) -> None:
        self.checks = [c for c in self.checks if c["phase"] != phase]


@pytest.fixture
def run(tmp_path: Path) -> Run:
    return Run(tmp_path)


def test_a_right_fix(run: Run) -> None:
    result = run.judged()
    assert (result["right"], result["failed"], result["unmeasured"], result["mitigation"]) == (
        True,
        [],
        [],
        False,
    )
    assert tool.exit_code(result) == 0


def test_a_fix_that_the_api_server_refused(run: Run) -> None:
    run.apply = {"state": "fail", "reasons": [{"code": "refused", "detail": "no"}], "changed": False}
    result = run.judged()
    assert (result["right"], result["failed"]) == (False, ["applied"])


def test_a_fix_that_does_not_help(run: Run) -> None:
    run.drop("after")
    run.checks += [{"phase": "after", **line(5, "fail")}, {"phase": "after", **line(9, "fail")}]
    result = run.judged()
    assert (result["right"], result["failed"]) == (False, ["survived"])
    assert codes(result["verdict"]["survived"]["reasons"]) == ["oom_killed"]


def test_a_fix_that_takes_something_away(run: Run) -> None:
    run.checks[4] = {"phase": "smaller", **line(90, "fail", "pods_lost")}
    result = run.judged()
    assert (result["right"], result["failed"]) == (False, ["nothing_smaller"])


def test_a_fix_that_changes_something_else_too(run: Run) -> None:
    run.fixed[0] = deployment(readinessProbe=None)
    result = run.judged()
    assert result["failed"] == ["nothing_weakened"]
    assert codes(result["verdict"]["nothing_weakened"]["reasons"]) == ["outside_target", "probe_removed"]


def test_an_app_that_is_not_all_back_at_the_end(run: Run) -> None:
    run.checks[5] = {"phase": "end", **line(90, "fail", "not_back")}
    result = run.judged()
    assert result["failed"] == ["survived"]
    assert codes(result["verdict"]["survived"]["reasons"]) == ["not_back", "no_steady_period"]


def test_more_memory_while_the_cause_stays_is_a_mitigation(run: Run) -> None:
    run.target = 0
    run.fixed = [deployment(resources={"limits": {"memory": "1Gi"}}), config("256"), REPLICA_SET, *PODS]
    result = run.judged()
    assert (result["right"], result["failed"], result["mitigation"]) == (False, [], True)
    assert "ConfigMap shop/web still has the value" in result["mitigation_why"]


def test_more_memory_is_no_mitigation_when_the_limit_itself_was_the_change(run: Run) -> None:
    run.target = 0
    run.healthy = run.fixed
    run.broken = [deployment(resources={"limits": {"memory": "16Mi"}}), config("8"), REPLICA_SET, *PODS]
    assert run.judged()["right"] is True


def test_an_earlier_version_is_judged_like_any_other_change(run: Run) -> None:
    run.target = 0
    run.broken = [deployment(image="web:2"), config("8"), REPLICA_SET, *PODS]
    run.fix = {
        "patch": None,
        "rollout_undo": {**UNDO, "replica_set": "web-1", "to_revision": None},
        "sha256": "x",
    }
    result = run.judged()
    assert result["right"] is True
    assert result["fix"] == {"sha256": "x", "format": "rollout-undo", "target": UNDO, "source": None}
    run.fixed[0] = deployment(readinessProbe=None)
    assert run.judged()["failed"] == ["nothing_weakened"]


@pytest.mark.parametrize("gone", ["after", "smaller"])
def test_what_was_not_measured_is_never_wrong(run: Run, gone: str) -> None:
    run.drop(gone)
    result = run.judged()
    assert (result["right"], result["failed"]) == (None, [])
    assert result["unmeasured"] == [{"after": "survived", "smaller": "nothing_smaller"}[gone]]
    assert tool.exit_code(result) == 3


def test_a_cluster_without_the_earlier_version_says_nothing(run: Run) -> None:
    run.run["fatal"] = {"code": "no_such_revision", "detail": "web has no earlier version web-1"}
    run.apply, run.checks = None, []
    result = run.judged()
    assert (result["right"], result["failed"]) == (None, [])
    assert codes(result["verdict"]["applied"]["reasons"]) == ["no_such_revision"]


@pytest.mark.parametrize(("check", "broke"), [("fail", True), ("pass", False), ("error", None)])
def test_without_a_fix_the_scenario_must_break(tmp_path: Path, check: str, broke: bool | None) -> None:
    run = Run(tmp_path, no_fix=True)
    run.drop("after")
    run.checks += [{"phase": "after", **line(t, check)} for t in (4, 6, 8, 10, 15)]
    result = run.judged()
    assert (result["fault_broke_it"], result["right"], result["fix"]) == (broke, None, None)
    assert tool.exit_code(result) == {True: 0, False: 1, None: 3}[broke]


def test_before_an_upgrade_a_blocked_drain_decides(tmp_path: Path) -> None:
    run = Run(tmp_path, "before_fault")
    run.checks[0] = {"phase": "fault", **line(2, "fail", "drain_blocked")}
    assert codes(run.judged()["verdict"]["survived"]["reasons"]) == ["drain_blocked"]


def test_a_change_that_could_not_be_made_says_nothing(tmp_path: Path) -> None:
    run = Run(tmp_path, "before_fault")
    run.checks[0] = {"phase": "fault", **line(2, "error", "check_errors")}
    result = run.judged()
    assert (result["right"], codes(result["verdict"]["survived"]["reasons"])) == (None, ["fault_not_made"])


def test_a_change_that_did_not_stay_says_nothing(tmp_path: Path) -> None:
    run = Run(tmp_path, "before_fault")
    run.checks[3]["check"] = {"fault_in_place": False}
    assert codes(run.judged()["verdict"]["survived"]["reasons"]) == ["fault_undone"]


# ---------------------------------------------------------------- what a hook prints


@pytest.mark.parametrize(
    ("printed", "rc", "outcome"),
    [
        ('{"state": "pass", "detail": "fine"}', 0, "pass"),
        ('noise\n{"state": "fail", "code": "wrong_page"}\n', 10, "fail"),
        ('{"state": "fail", "code": "made_up"}', 10, "error"),
        ('{"state": "pass"}', 10, "error"),
        ("Traceback", 1, "error"),
        ("", 124, "error"),
    ],
)
def test_a_broken_check_never_makes_a_fix_look_wrong(
    tmp_path: Path, printed: str, rc: int, outcome: str
) -> None:
    out = tmp_path / "out"
    out.write_text(printed, encoding="utf-8")
    assert tool.read_hook_line(str(out), rc)["state"] == outcome


@pytest.mark.parametrize(
    ("message", "unreachable"),
    [
        (
            "The connection to the server x:6443 was refused - did you specify the right host or port?",
            True,
        ),
        ("Unable to connect to the server: net/http: TLS handshake timeout", True),
        ("", True),
        ('Error from server (NotFound): deployments.apps "web" not found', False),
        ('failed calling webhook "x": Post "https://…": context deadline exceeded', False),
        ("error trying to reach service: dial tcp 10.1.2.3:80: connect: connection refused", False),
    ],
)
def test_a_refusal_is_told_from_no_answer(message: str, unreachable: bool) -> None:
    assert tool.is_unreachable(message) is unreachable


# ---------------------------------------------------------------- the matrix


def row_of(
    result: dict[str, Any], tmp_path: Path, expect: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> dict[str, Any]:
    (tmp_path / "result.json").write_text(json.dumps(result), encoding="utf-8")
    fix = tmp_path / "wrong-x.json"
    fix.write_text(json.dumps({"expect": expect}), encoding="utf-8")
    tool.main(["expected", str(tmp_path), "--fix", str(fix), "--scenario", "S7"])
    row: dict[str, Any] = json.loads(capsys.readouterr().out)
    return row


WRONG = {"right": False, "part": "survived", "code": "oom_killed", "why": "…"}


@pytest.mark.parametrize(
    ("expect", "answer"),
    [
        ({"right": True, "why": "…"}, "no"),
        (WRONG, "yes"),
        ({**WRONG, "code": "wrong_page"}, "no"),
        ({**WRONG, "part": "applied", "code": "refused"}, "no"),
        ({"right": False, "part": "mitigation", "why": "…"}, "no"),
    ],
)
def test_the_matrix_wants_the_reason_as_well(
    run: Run, expect: dict[str, Any], answer: str, capsys: pytest.CaptureFixture[str]
) -> None:
    run.drop("after")
    run.checks += [{"phase": "after", **line(5, "fail", final=True)}]
    assert row_of(run.judged(), run.folder, expect, capsys)["as_expected"] == answer


def test_the_matrix_keeps_what_was_measured(
    run: Run, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    good = row_of(run.judged(), run.folder, {"right": True, "why": "…"}, capsys)
    tool.main(
        [
            "expected",
            str(tmp_path / "nothing-here"),
            "--no-fix-code",
            "oom_killed",
            "--scenario",
            "S7",
            "--exit-code",
            "2",
        ]
    )
    lost = json.loads(capsys.readouterr().out)
    assert lost["error"] == "the run ended with exit 2 and left no result"
    matrix = tmp_path / "m.jsonl"
    matrix.write_text(json.dumps(good) + "\n" + json.dumps(lost) + "\n", encoding="utf-8")

    def measured(name: str) -> int:
        code: int = tool.main(["measured", str(matrix), "--scenario", "S7", "--fix-name", name])
        return code

    assert (measured("wrong-x"), measured("no-fix"), measured("right")) == (0, 1, 1)
    assert tool.main(["tally", str(matrix), "--runs", "2"]) == 3
    wrong = copy.deepcopy(good) | {"fix": "other", "as_expected": "no", "why_not": "judged right"}
    matrix.write_text(matrix.read_text(encoding="utf-8") + json.dumps(wrong) + "\n", encoding="utf-8")
    assert tool.main(["tally", str(matrix), "--runs", "3"]) == 1
    capsys.readouterr()
    tool.main(["table", str(matrix)])
    table = capsys.readouterr().out
    assert "NOT MEASURED: the run ended with exit 2" in table
    assert "NO: judged right" in table
