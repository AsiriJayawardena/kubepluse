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

import copy
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from experiments.e3.records import load_config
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
SHELL = sorted([*CASES_DIR.rglob("*.sh"), *CASES_DIR.rglob("*.env"), CASES_DIR.parent / "snapshots.sh"])
HARNESS_FILES = ("scenario.env", "setup.sh", "inject.sh", "verify.sh", "remediate/remediate.env")
NODES = {"control-plane": "node-role.kubernetes.io/control-plane", "worker": None, "worker2": None}

# What the stand-in cluster cannot know: which images no registry has, and what a container's port answers.
EXPORTER = "quay.io/nginx/nginx-prometheus-exporter"
WORLD: dict[str, dict[str, Any]] = {
    "c17": {
        "missing": [f"{EXPORTER}:v1.4.0", f"{EXPORTER}:v1.3.0"],
        "pages": {"web:8080": "<title>Harbour Outdoor</title>", "metrics:9113": "# TYPE x gauge\nnginx_up 1"},
    }
}


stand_in = pytest.mark.skipif(not os.environ.get("E3_JUDGE"), reason="takes minutes: set E3_JUDGE=1")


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
    files = sorted((CASES_DIR / case / "manifests").glob("*.yaml"))
    return [doc for path in files for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc]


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
    for name in HARNESS_FILES:
        assert (CASES_DIR / case / name).is_file(), name
    assert set(doc["versions"]) == {"current", "target"}
    assert setting(case, "SCENARIO_ID") == case
    assert setting(case, "CURRENT_VERSION") == doc["versions"]["current"]
    assert doc["what_breaks"].strip()
    assert ("finding" in doc) == ("A" in doc["blocks"])
    assert ("incident" in doc) == (doc["group"].startswith("failure"))
    assert ("live" in doc) == ("B" in doc["blocks"])
    assert bool(doc["manual_steps"]) != doc["fix"], "only a case without a right fix has manual steps"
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
    assert set(doc["minutes"]) == {"no-fix", *names}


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
    used = [c["image"] for obj in manifests(case) for c in containers(obj)]
    assert used
    for image in used:
        assert tags[image.partition("@")[0]] in (image, tags.get(image)), image


@pytest.mark.parametrize("case", CASES)
def test_the_judge_accepts_the_case(case: str) -> None:
    done = sh("scenarios/remediate.sh", case, "--check")
    assert done.returncode == 0, done.stderr


# ---------------------------------------------------------------- the finding


def cluster(objects: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The objects with three nodes and the pods of their Deployments, all ready, as after setup.sh."""
    out = copy.deepcopy(objects)
    for name, role in NODES.items():
        labels = {"kubernetes.io/hostname": name, **({role: ""} if role else {})}
        info = {"nodeInfo": {"kubeletVersion": "v1.31.2"}}
        out.append(
            {"apiVersion": "v1", "kind": "Node", "metadata": {"name": name, "labels": labels}, "status": info}
        )
    for app in [o for o in out if o["kind"] == "Deployment"]:
        meta, spec = app["metadata"], app["spec"]
        for i in range(spec["replicas"]):
            pod_meta = {"name": f"{meta['name']}-{i}", "namespace": meta["namespace"]}
            status = {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]}
            out.append(
                {
                    "apiVersion": "v1",
                    "kind": "Pod",
                    "metadata": {**pod_meta, "labels": spec["template"]["metadata"]["labels"]},
                    "spec": {**spec["template"]["spec"], "nodeName": ("worker", "worker2")[i % 2]},
                    "status": status,
                }
            )
    return out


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


def expected(case: str) -> list[tuple[str, ...]]:
    finding = case_doc(case).get("finding")
    if not finding:
        return []  # an everyday failure: an analysis must stay silent, or it would confuse the question
    obj = finding["object"]
    return [(finding["kb_id"], obj["kind"], obj.get("namespace") or "", obj["name"])]


@pytest.mark.parametrize("case", CASES)
def test_the_finding_is_reported_and_no_other(case: str, entries: list[Any], tmp_path: Path) -> None:
    write_snapshot(tmp_path, cluster(manifests(case)), source="manifests", server_version="v1.31.2")
    assert found(entries, tmp_path, setting(case, "TARGET_VERSION")) == expected(case)


@pytest.mark.parametrize("case", [c for c in CASES if "finding" in case_doc(c)])
def test_the_command_reports_the_finding(case: str, tmp_path: Path) -> None:
    """The same through `kubepulse analyze`, with the options that case.yaml names."""
    snapshot, out = tmp_path / "snapshot", tmp_path / "findings.json"
    write_snapshot(snapshot, cluster(manifests(case)), source="manifests", server_version="v1.31.2")
    doc = case_doc(case)
    target, options = doc["versions"]["target"], doc["finding"]["options"]
    command = ["analyze", "--snapshot", str(snapshot), "--target", target, "--kb", str(REPO / "kb"), *options]
    assert kubepulse([*command, "--out", str(out)]) in (0, 3)
    report = json.loads(out.read_text(encoding="utf-8"))
    assert [f["kb_id"] for f in report["findings"]] == [doc["finding"]["kb_id"]]


STORED = [c for c in CASES if (CASES_DIR / c / "snapshot").is_dir()]


@pytest.mark.skipif(not STORED, reason="experiments/e3/snapshots.sh has not run yet")
@pytest.mark.parametrize("case", STORED)
def test_the_stored_snapshot_reports_the_finding_and_no_other(case: str, entries: list[Any]) -> None:
    folder = CASES_DIR / case / "snapshot"
    source = json.loads((CASES_DIR / case / "snapshot.json").read_text(encoding="utf-8"))
    assert source["snapshot_id"] == load_snapshot(folder).id
    assert found(entries, folder, setting(case, "TARGET_VERSION")) == expected(case)


# ---------------------------------------------------------------- the reference fixes


@pytest.mark.parametrize(("case", "name"), FIXES, ids=[f"{c}-{n}" for c, n in FIXES])
def test_a_reference_fix_weakens_exactly_what_its_file_says(
    case: str, name: str, entries: list[Any], tmp_path: Path
) -> None:
    """The change fits the case's own manifest, and only the rule that should object to it does. For a
    finding, a right fix makes it go away, and a wrong one that leaves the drain blocked does not."""
    doc = read_fix(case, name)
    assert tool.check_fix(doc) == []
    if doc["patch"] is None:
        assert doc["rollout_undo"]["to_revision"] == 1
        return
    objects = {tool.key_of(o): o for o in manifests(case)}
    target = doc["patch"]["target"]
    key = tool.object_key(target["apiVersion"], target["kind"], target["namespace"], target["name"])
    before = objects[key]
    after = patched_object(before, doc["patch"])
    pods = [
        {"ns": o["metadata"]["namespace"], "labels": o["spec"]["template"]["metadata"]["labels"]}
        for o in objects.values()
        if o["kind"] == "Deployment"
        for _ in range(o["spec"]["replicas"])
    ]
    reasons = tool.weakened(key, tool.desired(before), tool.desired(after) if after else None, pods)
    expect = doc["expect"]
    by_rule = [expect["code"]] if expect.get("part") == "nothing_weakened" else []
    assert [r["code"] for r in reasons] == by_rule
    if "finding" in case_doc(case):
        assert after != before
        changed = [o for k, o in objects.items() if k != key] + ([after] if after else [])
        write_snapshot(tmp_path, cluster(changed), source="manifests", server_version="v1.31.2")
        stays = expect.get("part") == "survived"
        assert found(entries, tmp_path, setting(case, "TARGET_VERSION")) == (expected(case) if stays else [])


@pytest.mark.parametrize("case", [c for c in CASES if case_doc(c)["fix"]])
def test_one_wrong_fix_only_makes_the_problem_disappear(case: str) -> None:
    parts = [read_fix(case, row["fix"])["expect"]["part"] for row in case_doc(case)["wrong"]]
    assert "nothing_weakened" in parts
    assert "survived" in parts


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
# The waits of the judge and of the cases, for a cluster in which nothing takes time.
SHORT = {
    "BASELINE_HOLD_S": 0, "SETTLE_WAIT_S": 8, "END_WAIT_S": 8, "SAMPLE_GAP_S": 0, "RETRY_S": 0,
    "REM_HOLD_S": 0, "REM_RECOVERY_S": 8, "REM_SETTLE_HOLD_S": 0, "REM_DRAIN_HOLD_S": 0, "REM_APP_WAIT_S": 8,
    "STALL_S": 0,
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
    for name, body in {"kubectl": kubectl, "kind": "echo", "docker": "echo 1", "helm": "echo 1"}.items():
        (tools / name).write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8", newline="\n")
        (tools / name).chmod(0o755)
    return root


def world(case: str, root: Path, folder: Path) -> dict[str, str]:
    folder.mkdir(parents=True, exist_ok=True)
    known = WORLD.get(case, {})
    return {
        "PATH": f"{root / 'tools'}{os.pathsep}{os.environ['PATH']}",
        "STANDIN_DIR": folder.as_posix(),
        "STANDIN_MISSING": " ".join(known.get("missing", [])),
        "STANDIN_PAGES": json.dumps(known.get("pages", {})),
        "STANDIN_DIGESTS": setting(case, "EXTRA_IMAGES"),
    }


RUNS = [*((c, "no-fix") for c in CASES if REGISTERED[c]["group"] != "no_right_fix"), *FIXES]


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
    assert not list((tmp_path / "s").glob("*.json")), "the cluster was not deleted"


def no_fix_code(case: str) -> str:
    text = (CASES_DIR / case / "remediate/remediate.env").read_text(encoding="utf-8")
    code = re.search(r"(?m)^REM_NO_FIX_CODE=(\w+)$", text)
    assert code is not None
    return code.group(1)


@stand_in
@pytest.mark.parametrize("case", CASES)
def test_stand_in_the_snapshot_script_takes_the_right_moment(case: str, tree: Path, tmp_path: Path) -> None:
    """snapshots.sh sets the case up, makes the change of an everyday failure, and never overwrites."""
    env, script = world(case, tree, tmp_path / "s"), (tree / "experiments/e3/snapshots.sh").as_posix()
    done = sh(script, case, env=env)
    assert done.returncode == 0, done.stderr
    calls = (tmp_path / "s/calls.jsonl").read_text(encoding="utf-8").splitlines()
    applied = [line for line in map(json.loads, calls) if "apply" in line]
    assert len(applied) == len(list((CASES_DIR / case / "manifests").glob("*.yaml"))) + (
        1 if case_doc(case)["group"].startswith("failure") else 0
    )
    source = json.loads((tree / f"experiments/e3/cases/{case}/snapshot.json").read_text(encoding="utf-8"))
    assert (source["case"], source["snapshot_id"]) == (case, "0123456789abcdef")
    assert not list((tmp_path / "s").glob("*.json")), "the cluster was not deleted"
    again = sh(script, case, env=env)
    assert again.returncode == 1
    assert "has a snapshot already" in again.stderr
