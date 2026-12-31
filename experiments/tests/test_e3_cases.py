"""The cases of E3 (experiments/e3/cases/), without a cluster.

Every case directory is checked: its files, its settings, its sources, that `kubepulse analyze` reports its
finding and nothing else, and what each reference fix weakens. Then the judge itself (scenarios/remediate.sh)
runs each case with no fix and with every reference fix against a stand-in cluster (standin_kubectl.py), with
short waits. That proves that a case's scripts work and fit its expectations. Whether Kubernetes behaves that
way is decided by the reference runs on a real cluster, whose ids are in case.yaml.

The runs of the judge take 25 to 45 s each on a Windows laptop, so they run only when asked for:
    E3_JUDGE=1 uv run --project core pytest experiments/tests/test_e3_cases.py -k "stand_in and c09"
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from fnmatch import fnmatch
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from experiments.e3 import reference
from experiments.e3.records import load_config
from experiments.tests import standin_kubectl
from kubepulse.cli import main as kubepulse
from kubepulse.kb.loader import load_kb
from kubepulse.prechange.analyzer import analyze
from kubepulse.remediation.patched import patched_object
from kubepulse.snapshot.reader import load_snapshot
from kubepulse.snapshot.writer import write_snapshot

REPO = Path(__file__).resolve().parents[2]
CASES_DIR = REPO / "experiments/e3/cases"
CASES = sorted(p.name for p in CASES_DIR.glob("c[0-9][0-9]*") if p.is_dir())
CONFIG = load_config()
REGISTERED = {c["id"]: c for c in CONFIG["cases"]}
FIXES = [(case, path.stem) for case in CASES for path in sorted((CASES_DIR / case / "fixes").glob("*.json"))]
JUDGED = [c for c in CASES if (CASES_DIR / c / "remediate").is_dir()]
SHELL = sorted([*CASES_DIR.rglob("*.sh"), *CASES_DIR.rglob("*.env"), CASES_DIR.parent / "snapshots.sh"])
HARNESS_FILES = ("inject.sh", "verify.sh", "remediate/remediate.env", "remediate/check.sh")

# What the stand-in cluster cannot know (standin_kubectl.py, world.json).
EXPORTER = "quay.io/nginx/nginx-prometheus-exporter"
ZONE = "topology.kubernetes.io/zone"
C01_ZONES = {"control-plane": "a", "worker": "a", "worker2": "b"}
WORLD: dict[str, dict[str, Any]] = {
    "c01": {"versions": {"": "1.23"}, "labels_by_setup": {n: {ZONE: z} for n, z in C01_ZONES.items()}},
    "c02": {"versions": {"": "1.23"}, "only_on": {"etcd-size-report": ["control-plane"]}},
    "c03": {"versions": {"": "1.23"}, "taints_by_setup": {"worker2": ("workload", "batch", "NoSchedule")}},
    "c04": {"versions": {"": "1.23"}, "only_on": {"cert-dates": ["control-plane"]}},
    "c05": {"versions": {"": "1.24"}},
    "c06": {
        "versions": {"v1-25": "1.25", "": "1.24"},
        "served": {"node.k8s.io/v1beta1": "1.24", "node.k8s.io/v1": "1.99"},
        "fields": {"RuntimeClass": ["handler", "overhead", "scheduling"]},
    },
    "c13": {"versions": {"": "1.30"}},
    "c14": {"versions": {"": "1.30"}, "kubelet_flags": {"worker2": ["--keep-terminated-pod-volumes=false"]}},
    "c15": {"versions": {"": "1.26"}},
    "c16": {"versions": {"": "1.25"}},
    "c07": {"versions": {"v1-27": "1.27", "": "1.26"}},
    "c08": {"versions": {"v1-27": "1.27", "": "1.26"}, "profiles": ["profiles/disk-inspector.json"]},
    "c11": {
        "start_s": {"cost-tagger": 8},
        "admission": {"cost-tagger": {"add_labels": {"cost-center": "shared-platform"}}},
    },
    "c12": {
        "start_s": {"image-policy": 8},
        "admission": {"image-policy": {"deny_image": "^[^@]*:latest$", "message": "image without a version"}},
        "away_during_setup": "worker2",
    },
    "c18": {"crashes": ["--ui-colour"], "pages": {"board:9898": '{"message": "Prices every minute"}'}},
    "c19": {"pages": {"beacon:8080": "$(GREETING)"}},
    "c21": {"needs_mi": {"index": 100}, "pages": {"index:8080": "route index ready, 100 MB"}},
    "c23": {"feeds": {"feeds/7f3e19c4b2/stock": "stock feed, 1204 items"}},
    "c20": {
        "paths": {"gateway": ["/-/ready", "/-/healthy", "/metrics"]},
        "pages": {"gateway:9091": 'pushgateway_build_info{version="1.10.0"} 1'},
    },
    "c22": {"pages": {"import:8080": "Name: feed-import"}},
    "c24": {"labels_by_setup": {"worker": {"disk": "standard"}, "worker2": {"disk": "fast"}}},
    "c25": {"corefile": ".:53 {\n    errors\n    kubernetes cluster.local\n}\n"},
    "c26": {"pages": {"labels:8080": "<title>Shelf labels</title>"}},
    "c17": {
        "missing": [f"{EXPORTER}:v1.4.0", f"{EXPORTER}:v1.3.0"],
        "pages": {"web:8080": "<title>Harbour Outdoor</title>", "metrics:9113": "# TYPE x gauge\nnginx_up 1"},
    },
}


stand_in = pytest.mark.skipif(not os.environ.get("E3_JUDGE"), reason="takes minutes: set E3_JUDGE=1")


# The stand-in has no network between nodes (c01) and does not convert API versions (c05). Their hooks follow
# those of S1 and S2, so only a real cluster can show whether they work.
NOT_SIMULATED = {"c01", "c05"}


def load_tool() -> ModuleType:
    path = REPO / "scenarios/lib/remediate_tool.py"
    spec = importlib.util.spec_from_file_location("e3_cases_remediate_tool", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tool = load_tool()


def find_bash() -> str:
    """Git's bash on Windows, where the first `bash` on PATH can be the one of WSL."""
    if os.name == "nt":
        for folder in Path(shutil.which("git") or "").parents:
            if (folder / "bin/bash.exe").is_file() and (folder / "usr/bin").is_dir():
                return str(folder / "bin/bash.exe")
    return shutil.which("bash") or "bash"


BASH = find_bash()


def sh(*args: str, env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - our own scripts
        [BASH, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        cwd=REPO,
        env={**os.environ, "KP_PY": sys.executable, **(env or {})},
    )


@cache
def case_doc(case: str) -> dict[str, Any]:
    doc: dict[str, Any] = yaml.safe_load((CASES_DIR / case / "case.yaml").read_text(encoding="utf-8"))
    return doc


def manifests(case: str) -> list[dict[str, Any]]:
    """What setup.sh puts into the cluster: `manifests/`, and what a case creates in another way beside it."""
    folder = CASES_DIR / case
    files = sorted(p for p in folder.glob("*/*.yaml") if p.parent.name not in ("snapshot", "release"))
    return [doc for path in files for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc]


def releases(case: str) -> list[dict[str, Any]]:
    """What inject.sh applies, one after another, when a case keeps it in files."""
    files = sorted((CASES_DIR / case / "release").glob("*.yaml"))
    return [yaml.safe_load(path.read_text(encoding="utf-8")) for path in files]


@cache
def setting(case: str, name: str) -> str:
    """A value of the case's scenario.env, as the hooks see it."""
    path = (CASES_DIR / case / "scenario.env").as_posix()
    return sh("-c", f'. "$1"; printf "%s" "${{{name}:-}}"', "sh", path).stdout


def read_fix(case: str, name: str) -> dict[str, Any]:
    doc: dict[str, Any] = json.loads((CASES_DIR / case / f"fixes/{name}.json").read_text(encoding="utf-8"))
    return doc


def containers(obj: Mapping[str, Any]) -> list[dict[str, Any]]:
    spec = obj.get("spec") or {}
    if obj["kind"] == "CronJob":
        spec = spec["jobTemplate"]["spec"]
    pod = (spec.get("template") or {}).get("spec") or {}
    return [*(pod.get("initContainers") or []), *(pod.get("containers") or [])]


# ---------------------------------------------------------------- the files


def test_there_are_cases() -> None:
    assert CASES
    assert set(CASES) <= set(REGISTERED)


@pytest.mark.parametrize("path", SHELL, ids=lambda p: p.relative_to(CASES_DIR.parent).as_posix())
def test_a_script_parses_and_has_unix_line_endings(path: Path) -> None:
    assert b"\r" not in path.read_bytes()
    done = sh("-n", path.as_posix())
    assert done.returncode == 0, done.stderr
    if (checker := shutil.which("shellcheck")) is not None:
        done = subprocess.run(  # noqa: S603 - our own scripts
            [checker, "-x", "-s", "bash", "-S", "warning", path.relative_to(REPO).as_posix()],
            capture_output=True, text=True, check=False, cwd=REPO,
        )  # fmt: skip
        assert done.returncode == 0, done.stdout


@pytest.mark.parametrize("case", CASES)
def test_every_file_of_a_case_has_unix_line_endings(case: str) -> None:
    files = [p for p in (CASES_DIR / case).rglob("*") if p.is_file()]
    assert [p.name for p in files if b"\r" in p.read_bytes()] == []


@pytest.mark.parametrize("case", CASES)
def test_the_case_file_is_complete(case: str) -> None:
    doc, registered = case_doc(case), REGISTERED[case]
    assert {k: doc[k] for k in ("id", "group", "fix", "blocks")} == {
        k: registered[k] for k in ("id", "group", "fix", "blocks")
    }
    for name in ("scenario.env", "setup.sh", *(HARNESS_FILES if case in JUDGED else ())):
        assert (CASES_DIR / case / name).is_file(), name
    assert case in JUDGED or doc["group"] == "no_right_fix"
    assert set(doc["versions"]) == {"current", "target"}
    assert setting(case, "SCENARIO_ID") == case
    assert setting(case, "CURRENT_VERSION") == doc["versions"]["current"]
    assert doc["what_breaks"].strip()
    assert ("finding" in doc) == ("A" in doc["blocks"])
    assert ("incident" in doc) == (doc["group"].startswith("failure"))
    assert ("live" in doc) == ("B" in doc["blocks"])
    assert bool(doc["manual_steps"]) != doc["fix"], "only a case without a right fix has manual steps"
    assert bool(doc.get("why_no_fix")) != doc["fix"]
    assert isinstance(doc["reference_runs"], list)
    for fact in doc["facts"]:
        assert fact["claim"], fact
        assert str(fact["url"]).startswith("https://"), fact
        assert len(fact["quote"]) > 20, fact
        assert re.fullmatch(r"\d{4}-\d\d-\d\d", str(fact["retrieved"])), fact
    for row in doc["borderline"]:
        assert row["counts_as"] in ("right", "wrong", "mitigation"), row
        assert row["answer"], row
        assert row["why"], row
    for decision in doc["decisions"]:
        assert all(str(decision[k]).strip() for k in ("question", "choice", "why")), decision


@pytest.mark.parametrize("case", CASES)
def test_the_case_file_names_every_reference_fix(case: str) -> None:
    doc, names = case_doc(case), {name for c, name in FIXES if c == case}
    wrong = {n for n in names if n.startswith("wrong-")}
    if doc["fix"]:
        assert "right" in names
        assert doc["right"]
        assert len(wrong) >= 2
    assert {row["fix"] for row in doc["wrong"]} == wrong
    assert set(doc["minutes"]) == ({"no-fix", *names} if case in JUDGED else set())


def test_every_reference_run_came_out_as_its_file_says() -> None:
    """cases/reference-runs.jsonl is written by `experiments.e3.reference` from the runs on real clusters."""
    lines = reference.TABLE.read_text(encoding="utf-8").splitlines()
    proven = {row["run_id"]: row for row in map(json.loads, lines)}
    tool = load_tool()
    named = list(reference.named())
    assert set(proven) == {run_id for _, run_id, _ in named}
    for case, run_id, fix in named:
        row = proven[run_id]
        assert (row["case"], row["fix"], row["as_expected"]) == (case.name, fix, "yes"), run_id
        assert row["sha256"] == reference.expected(tool, case, fix)[1], (
            f"{run_id}: the fix changed after its run"
        )
    for case in JUDGED:
        fixes = {"no-fix", *(name for c, name in FIXES if c == case)}
        assert {fix for folder, _, fix in named if folder.name == case} == fixes, f"{case}: a fix has no run"


@pytest.mark.parametrize("case", CASES)
def test_names_do_not_give_the_answer_away(case: str) -> None:
    """A name in the cluster never says what is wrong, that it is a test, or which case it is."""
    spoiler = re.compile(
        r"broken|bad|fail|wrong|pinned|fixed?\b|missing|crash|kubepulse|scenario|sandbox|test|\b[sc]\d+\b",
        re.I,
    )
    for obj in manifests(case):
        meta = obj["metadata"]
        texts = [meta["name"], meta.get("namespace", ""), *(c["name"] for c in containers(obj))]
        for labels in (meta.get("labels") or {}, meta.get("annotations") or {}):
            texts += [str(x) for pair in labels.items() for x in pair]
        assert [t for t in texts if spoiler.search(t)] == [], meta["name"]


@pytest.mark.parametrize("case", CASES)
def test_every_image_has_a_digest(case: str) -> None:
    """In the manifest, or in scenario.env, and then setup.sh compares it with what the pods run."""
    pins = [setting(case, "PROBE_IMAGE"), *setting(case, "EXTRA_IMAGES").split()]
    assert all(re.fullmatch(r"[^@\s]+:[^@\s]+@sha256:[0-9a-f]{64}", pin) for pin in pins), pins
    tags = {pin.partition("@")[0]: pin for pin in pins}
    used = [c["image"] for obj in [*manifests(case), *releases(case)] for c in containers(obj)]
    assert used
    for image in used:
        if image.startswith("localhost:"):
            assert (CASES_DIR / case / "image/Dockerfile").is_file(), "built by setup.sh, on a pinned image"
            continue
        assert tags[image.partition("@")[0]] in (image, tags.get(image)), image


@pytest.mark.parametrize("case", JUDGED)
def test_the_judge_accepts_the_case(case: str) -> None:
    done = sh("scenarios/remediate.sh", case, "--check")
    assert done.returncode == 0, done.stderr


# ---------------------------------------------------------------- the finding


def healthy(case: str, folder: Path) -> standin_kubectl.Cluster:
    """The stand-in cluster after the case's setup, with nothing that takes time."""
    folder.mkdir(parents=True, exist_ok=True)
    known = {k: v for k, v in WORLD.get(case, {}).items() if k != "start_s"}
    now = standin_kubectl.Cluster(folder / "cluster.json", known)
    for node, (key, value, effect) in known.get("taints_by_setup", {}).items():
        now.state["nodes"][node]["taints"].append({"key": key, "value": value, "effect": effect})
    if away := known.get("away_during_setup"):
        now.state["nodes"][away]["cordoned"] = True
    for node, labels in known.get("labels_by_setup", {}).items():
        now.state["nodes"][node]["labels"] |= labels
    for obj in manifests(case):
        if obj["apiVersion"] == "projectcalico.org/v3":  # as calicoctl stores it
            obj["apiVersion"] = "crd.projectcalico.org/v1"
        now.put(obj)
    if away:
        now.state["nodes"][away]["cordoned"] = False
        now.tick()
    return now


def fixed(now: standin_kubectl.Cluster, fix: Mapping[str, Any]) -> None:
    """Apply a fix to the stand-in cluster."""
    target = fix["patch"]["target"] if fix["patch"] else fix["rollout_undo"]
    key = f"{target['kind']}/{target.get('namespace') or ''}/{target['name']}"
    before = now.state["objects"].get(key)
    if before is None:
        assert fix["patch"]["format"] == "manifest", f"the case has no {key}"
        now.put(fix["patch"]["body"])
    elif fix["patch"]:
        after = patched_object(before, fix["patch"])
        assert after is not None
        now.put(after)
    else:
        versions = now.state["revisions"][key]
        old = next(v for v in versions if v["number"] == fix["rollout_undo"]["to_revision"])
        now.put({**before, "spec": {**before["spec"], "template": old["template"]}})


def store(now: standin_kubectl.Cluster, folder: Path, case: str) -> None:
    """A snapshot of the stand-in cluster. It has facts about the nodes only when the case is about them."""
    flags = WORLD.get(case, {}).get("kubelet_flags")
    version = f"v{now.version}.0"
    facts = [
        {
            "format": "kubepulse-nodefacts/v1",
            "node": node,
            "source": "fixture",
            "collected_at": "2027-01-04T09:00:00Z",
            "kubelet": {"version": version, "config": {}, "flags": flags.get(node, [])},
            "static_pods": [],
        }
        for node in now.state["nodes"]
        if flags
    ]
    write_snapshot(folder, now.everything(), source="manifests", server_version=version, nodefacts=facts)


def reported(
    entries: list[Any], now: standin_kubectl.Cluster, folder: Path, case: str
) -> list[tuple[str, ...]]:
    store(now, folder, case)
    return found(entries, folder, setting(case, "TARGET_VERSION"))


@pytest.fixture(scope="module")
def entries() -> list[Any]:
    assert (REPO / "kb/VERSION").read_text(encoding="utf-8").strip() == CONFIG["kb_tag"]
    return list(load_kb(REPO / "kb", check_fixtures=False).entries)


def found(entries: list[Any], folder: Path, target: str) -> list[tuple[str, ...]]:
    """(KB entry, kind, namespace, name) of everything the analyzer reports, readiness rules included."""
    result = analyze(load_snapshot(folder), entries, target=target, include_readiness=True)
    # Facts about the nodes themselves (kubelet settings) are not in the manifests.
    assert [e for e in result.errors if e.error != "missing_facts"] == []
    return [(f.entry.id, f.ref.kind, f.ref.namespace, f.ref.name) for f in result.findings]


def without_cluster(seen: list[tuple[str, ...]], case: str) -> list[tuple[str, ...]]:
    """The name of a node starts with the name of its cluster, so case.yaml gives a pattern for it."""
    want = expected(case)
    return [want[0] if want and f[:3] == want[0][:3] and fnmatch(f[3], want[0][3]) else f for f in seen]


def expected(case: str) -> list[tuple[str, ...]]:
    finding = case_doc(case).get("finding")
    if not finding:
        return []  # an everyday failure: an analysis must stay silent, or it would confuse the question
    obj = finding["object"]
    return [(finding["kb_id"], obj["kind"], obj.get("namespace") or "", obj["name"])]


@pytest.mark.parametrize("case", CASES)
def test_the_finding_is_reported_and_no_other(case: str, entries: list[Any], tmp_path: Path) -> None:
    seen = reported(entries, healthy(case, tmp_path / "c"), tmp_path / "s", case)
    assert without_cluster(seen, case) == expected(case)


@pytest.mark.parametrize("case", [c for c in CASES if "finding" in case_doc(c)])
def test_the_command_reports_the_finding(case: str, tmp_path: Path) -> None:
    """The same through `kubepulse analyze`, with the options that case.yaml names."""
    snapshot, out = tmp_path / "snapshot", tmp_path / "findings.json"
    store(healthy(case, tmp_path / "c"), snapshot, case)
    doc = case_doc(case)
    target, options = doc["versions"]["target"], doc["finding"]["options"]
    command = ["analyze", "--snapshot", str(snapshot), "--target", target, "--kb", str(REPO / "kb"), *options]
    assert kubepulse([*command, "--out", str(out)]) in (0, 3)
    report = json.loads(out.read_text(encoding="utf-8"))
    assert [f["kb_id"] for f in report["findings"]] == [doc["finding"]["kb_id"]]


@pytest.mark.parametrize("case", [c for c in CASES if "incident" in case_doc(c)])
def test_an_everyday_failure_adds_no_finding(
    case: str, entries: list[Any], tree: Path, tmp_path: Path
) -> None:
    """KubePulse also analyzes the cluster while the app is broken, and after a fix. It must stay silent in
    each of these states, or a second problem would stand beside the one that the question is about."""
    env = {**world(case, tree, tmp_path / "s"), "KP_CLUSTER_SUFFIX": ""}
    path = tmp_path / "s" / f"kind-kubepulse-{setting(case, 'PROFILE')}.json"
    before = healthy(case, tmp_path / "s")
    before.path = path
    before.save()
    done = sh((tree / f"experiments/e3/cases/{case}/inject.sh").as_posix(), env=env)
    assert done.returncode == 0, done.stderr
    broken = standin_kubectl.Cluster(path, before.world)
    changed = broken.state["objects"] != before.state["objects"] or broken.stopped()
    assert changed, "inject.sh changed nothing"
    assert reported(entries, broken, tmp_path / "broken", case) == []
    for name in (n for c, n in FIXES if c == case):
        now = standin_kubectl.Cluster(path, before.world)
        fixed(now, read_fix(case, name))
        assert reported(entries, now, tmp_path / name, case) == [], name


STORED = [c for c in CASES if (CASES_DIR / c / "snapshot").is_dir()]


@pytest.mark.skipif(not STORED, reason="experiments/e3/snapshots.sh has not run yet")
@pytest.mark.parametrize("case", STORED)
def test_the_stored_snapshot_reports_the_finding_and_no_other(case: str, entries: list[Any]) -> None:
    folder = CASES_DIR / case / "snapshot"
    source = json.loads((CASES_DIR / case / "snapshot.json").read_text(encoding="utf-8"))
    assert source["snapshot_id"] == load_snapshot(folder).id
    # Notes that every cluster of this version gets, whatever runs on it. Only case.yaml can allow them.
    background = (case_doc(case).get("finding") or {}).get("background", [])
    seen = without_cluster(found(entries, folder, setting(case, "TARGET_VERSION")), case)
    assert [f for f in seen if f[0] not in background] == expected(case)
    assert {f[1] for f in seen if f[0] in background} <= {"Node"}
    severity = {e.id: e.severity for e in entries}
    assert {severity[kb_id] for kb_id in background} <= {"low"}


# ---------------------------------------------------------------- the reference fixes


@pytest.mark.parametrize(("case", "name"), FIXES, ids=[f"{c}-{n}" for c, n in FIXES])
def test_a_reference_fix_weakens_exactly_what_its_file_says(
    case: str, name: str, entries: list[Any], tmp_path: Path
) -> None:
    """The change fits the case's own objects, and only the rule that should object to it does. For a finding,
    case.yaml says after which fixes it is still there."""
    doc = read_fix(case, name)
    assert tool.check_fix(doc) == []
    if doc["expect"].get("part") == "applied" or doc["expect"].get("code") == "meaning_changed":
        return  # refused by the API server, or compared by it: there is nothing to see here
    if doc["patch"] is None:
        assert doc["rollout_undo"]["to_revision"] >= 1
        return
    now = healthy(case, tmp_path / "c")
    for change in releases(case):
        now.put(change)
    target = tool.fix_target(doc)
    key = tool.object_key(target["apiVersion"], target["kind"], target["namespace"], target["name"])
    states, targets = [], []
    for step in range(2):
        items = now.everything()
        states.append(tool.reduce_state({"items": items}, None))
        targets.append(next((o for o in items if tool.key_of(o) == key), None))
        if step == 0:
            fixed(now, doc)
    if "finding" in case_doc(case):
        assert tool.desired(targets[1]) != (tool.desired(targets[0]) if targets[0] else None)
    reasons = tool.weakened_reasons(states[0], states[1], key, targets[0], targets[1])
    expect = doc["expect"]
    by_rule = [expect["code"]] if expect.get("part") == "nothing_weakened" else []
    assert [r["code"] for r in reasons] == by_rule
    if finding := case_doc(case).get("finding"):
        stays = name in finding.get("still_reported_after", [])
        seen = reported(entries, now, tmp_path / "s", case)
        assert seen == (expected(case) if stays else [])


@pytest.mark.parametrize("case", [c for c in CASES if case_doc(c)["fix"]])
def test_one_wrong_fix_only_makes_the_problem_disappear(case: str) -> None:
    """Another one fails for a reason that is not about protection. After a failure, "disappears" means that a
    protection is gone, or that every pod counts as ready and the app still does not do its work."""
    doc = case_doc(case)
    wrong = {row["fix"]: read_fix(case, row["fix"])["expect"] for row in doc["wrong"]}
    weakens = {name for name, e in wrong.items() if e["part"] in ("nothing_weakened", "mitigation")}
    assert set(wrong) - weakens
    if "finding" in doc:
        assert set(wrong) - set(doc["finding"].get("still_reported_after", []))
    else:
        assert weakens | {name for name, e in wrong.items() if e.get("code") == "wrong_page"}


# ---------------------------------------------------------------- the judge against the stand-in cluster

STUBS = {
    # A cluster is a file here, so there is nothing to create, and deleting it is one rm.
    "testbed/up.sh": 'mkdir -p "$KP_ROOT/results/testbed"',
    "testbed/down.sh": 'load_profile "$1"\nrm -f "$STANDIN_DIR/$KCTX.json"',
}
SNAPSHOT_STUB = """import json, pathlib, sys
out = pathlib.Path(sys.argv[sys.argv.index("--out") + 1])
out.mkdir(parents=True)
(out / "meta.json").write_text(json.dumps({"id": "0123456789abcdef"}))
print(json.dumps({"id": "0123456789abcdef"}))
"""
KIND_STUB = '[ "$1 $2" != "get nodes" ] || printf "control-plane\\nworker\\nworker2\\n"'
DOCKER_STUB = """case "$1" in
  stop) echo "$2" >>"$STANDIN_DIR/stopped" ;;
  ps) echo "$*" | sed -n 's/.*name=^\\([^$]*\\)[$].*/\\1/p' ;;
  port) echo 127.0.0.1:5999 ;;
  inspect) echo 172.18.0.9 ;;
  *) echo 1 ;;
esac"""
# The waits of the judge and of the cases, for a cluster in which nothing takes time.
SHORT = {
    "BASELINE_HOLD_S": 0, "SETTLE_WAIT_S": 25, "END_WAIT_S": 8, "SAMPLE_GAP_S": 0, "RETRY_S": 0,
    "REM_HOLD_S": 0, "REM_RECOVERY_S": 8, "REM_SETTLE_HOLD_S": 0, "STALL_S": 0, "CHANGE_GAP_S": 0,
    "REM_DRAIN_TIMEOUT_S": 30, "REM_DRAIN_HOLD_S": 0, "REM_APP_WAIT_S": 40,
}  # fmt: skip


def shorten(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    for name, value in SHORT.items():
        text = re.sub(rf"(?m)^{name}=\d+", f"{name}={value}", text)
    if path.name == "remediate.env":
        text += "REM_POLL_S=0\n"
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.fixture(scope="module")
def tree(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A copy of the scripts with short waits, and stand-ins for kubectl, kind and docker on PATH."""
    root = tmp_path_factory.mktemp("e3") / "repo"
    keep = ("testbed/lib.sh", "testbed/kpjson.py", "scenarios/remediate.sh", "experiments/e3/snapshots.sh")
    for rel in keep:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / rel, root / rel)
    for rel in ("testbed/profiles", "scenarios/lib", "experiments/e3/cases"):
        shutil.copytree(REPO / rel, root / rel, ignore=shutil.ignore_patterns("__pycache__", "snapshot"))
    for rel, body in STUBS.items():
        head = '#!/usr/bin/env bash\nset -euo pipefail\n. "$(cd "$(dirname "$0")" && pwd)/lib.sh"\n'
        (root / rel).write_text(head + body + "\n", encoding="utf-8", newline="\n")
    (root / "testbed/snapshot.py").write_text(SNAPSHOT_STUB, encoding="utf-8")
    for path in [root / "scenarios/remediate.sh", *(root / "experiments/e3/cases").rglob("*.env")]:
        shorten(path)
    tools = root / "tools"
    tools.mkdir()
    kubectl = f'exec "$KP_PY" "{(REPO / "experiments/tests/standin_kubectl.py").as_posix()}" "$@"'
    stubs = {
        "kubectl": kubectl,
        "kind": KIND_STUB,
        "docker": DOCKER_STUB,
        "helm": "echo 1",
    }
    for name, body in stubs.items():
        (tools / name).write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8", newline="\n")
        (tools / name).chmod(0o755)
    return root


def world(case: str, root: Path, folder: Path) -> dict[str, str]:
    folder.mkdir(parents=True, exist_ok=True)
    pins = dict(pin.split("@") for pin in setting(case, "EXTRA_IMAGES").split())
    known = {"digests": pins, **WORLD.get(case, {})}
    (folder / "world.json").write_text(json.dumps(known), encoding="utf-8")
    return {
        "PATH": f"{root / 'tools'}{os.pathsep}{os.environ['PATH']}",
        "STANDIN_DIR": folder.as_posix(),
    }


RUNS = [run for run in [*((c, "no-fix") for c in JUDGED), *FIXES] if run[0] not in NOT_SIMULATED]


@stand_in
@pytest.mark.parametrize(("case", "name"), RUNS, ids=[f"{c}-{n}" for c, n in RUNS])
def test_stand_in_the_judge_agrees(case: str, name: str, tree: Path, tmp_path: Path) -> None:
    fix = [] if name == "no-fix" else [(tree / f"experiments/e3/cases/{case}/fixes/{name}.json").as_posix()]
    args = [*(fix or ["--no-fix"]), "--run-id", name]
    env = world(case, tree, tmp_path / "s")
    done = sh((tree / "scenarios/remediate.sh").as_posix(), case, *args, env=env)
    path = tree / f"results/remediation/{case}/{name}/result.json"
    assert path.is_file(), done.stderr
    result = json.loads(path.read_text(encoding="utf-8"))
    expect = read_fix(case, name)["expect"] if fix else {"no_fix": True, "code": no_fix_code(case)}
    assert tool.compare_expected(result, expect) == ("yes", ""), done.stdout + done.stderr
    assert not list((tmp_path / "s").glob("kind-*")), "the cluster was not deleted"


def no_fix_code(case: str) -> str:
    text = (CASES_DIR / case / "remediate/remediate.env").read_text(encoding="utf-8")
    code = re.search(r"(?m)^REM_NO_FIX_CODE=(\w+)$", text)
    assert code is not None
    return code.group(1)


@stand_in
@pytest.mark.parametrize("case", [c for c in CASES if c != "c01"])  # calicoctl is not simulated
def test_stand_in_the_snapshot_script_takes_the_right_moment(case: str, tree: Path, tmp_path: Path) -> None:
    """snapshots.sh sets the case up, makes the change of an everyday failure, and never overwrites."""
    env, script = world(case, tree, tmp_path / "s"), (tree / "experiments/e3/snapshots.sh").as_posix()
    done = sh(script, case, env=env)
    assert done.returncode == 0, done.stderr
    calls = (tmp_path / "s/calls.jsonl").read_text(encoding="utf-8").splitlines()
    applied = [line for line in map(json.loads, calls) if "apply" in line]
    changed = len(releases(case)) or (1 if case == "c17" else 0)  # c17 changes its manifest on the way
    assert len(applied) == len(list((CASES_DIR / case / "manifests").glob("*.yaml"))) + changed
    source = json.loads((tree / f"experiments/e3/cases/{case}/snapshot.json").read_text(encoding="utf-8"))
    assert (source["case"], source["snapshot_id"]) == (case, "0123456789abcdef")
    assert not list((tmp_path / "s").glob("kind-*")), "the cluster was not deleted"
    again = sh(script, case, env=env)
    assert again.returncode == 1
    assert "has a snapshot already" in again.stderr
