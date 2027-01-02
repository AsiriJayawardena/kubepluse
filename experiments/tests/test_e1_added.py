"""The comparison that was added to E1 (PREREG E1, amendment of 2027-01-02): inputs, scoring, rule lists."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from experiments.common.normalize import kb_categories
from experiments.e1.added import live, overlap, score
from experiments.e1.added.inputs import REPO, TOOLS, Planted, accepts, load_config, load_inputs, same_name

CONFIG = load_config()
INPUTS = {i.id: i for i in load_inputs(CONFIG)}
KB = kb_categories(REPO / "kb")
BUDGET = Planted("readiness", "PodDisruptionBudget", "s6", "s6-critical")


def test_the_inputs_hold_every_planted_risk_of_e1_and_e3() -> None:
    assert [len(INPUTS[i].planted) for i in ("S1", "S2", "S3", "S6", "S11")] == [1, 3, 1, 1, 1]
    assert sum(len(i.planted) for i in INPUTS.values() if i.id.startswith("c")) == 16
    assert INPUTS["S2-current"].absent == INPUTS["S2"].planted
    assert (INPUTS["empty"].planted, INPUTS["empty"].absent) == ((), ())
    assert INPUTS["S3"].moments == ("before", "control")
    # Some setups make a second cluster, of the target version. All that are named get deleted.
    two = {i.id for i in INPUTS.values() if len(i.profiles) == 2}
    assert two == {"S2", "S2-current", "c05", "c06", "c07", "c08"}
    assert INPUTS["c05"].profiles == ("single-v1-24", "single-v1-25")
    categories = {u.category for i in INPUTS.values() for u in i.planted}
    assert categories == set(CONFIG["accepted"])


@pytest.mark.parametrize(
    ("name", "text", "same"),
    [
        ("s6-critical", "s6/s6-critical (healthy 1/1, allowed 0)", True),
        ("s6-critical", "s6/s6-critical-2", False),
        ("web", "my-web", False),
        ("*worker2", "kubepulse-three-v1-30-fix2-worker2", True),
        ("*worker2", "kubepulse-three-v1-30-fix2-worker", False),
    ],
)
def test_an_object_is_found_as_a_whole_word(name: str, text: str, same: bool) -> None:
    assert same_name(name, text) is same


def finding(rule: str, **kw: Any) -> dict[str, Any]:
    return {"findings": [{"ruleId": rule, "severity": "HIGH", **kw}]}


def said(doc: Any, tool: str, unit: Planted = BUDGET) -> str:
    return score.outcome(doc, tool, unit, CONFIG["accepted"], KB)


def test_what_counts_as_found() -> None:
    assert accepts(["PDB-*"], "PDB-001")
    assert not accepts(["NODE-003"], "NODE-0031")
    rule = "rtz-k8s-preflight-pdb-blocks-drain"
    named = ["s6/s6-critical (healthy 1/1, allowed 0)"]
    assert said(finding(rule, affectedResources=named), "kube-upgrade-check") == "found"
    assert said(finding(rule, resourceName="s6/other and 2 more"), "kube-upgrade-check") == "rule only"
    assert said(finding("rtz-k8s-node-skew", affectedResources=named), "kube-upgrade-check") == "object only"
    resource = {"kind": "PodDisruptionBudget", "namespace": "s6", "name": "s6-critical"}
    assert said(finding("PDB-001", resources=[resource]), "kubepreflight") == "found"
    assert (
        said(finding("PDB-001", resources=[{**resource, "namespace": "x"}]), "kubepreflight") == "rule only"
    )
    cause = score.because(
        finding("PDB-001", resources=[resource]), "kubepreflight", BUDGET, CONFIG["accepted"]
    )
    assert cause == "PDB-001"
    assert said({"findings": []}, "kubepreflight") == "missed"
    assert said(None, "kubepreflight") == "failed"
    ours = {"object": {"kind": "PodDisruptionBudget", "namespace": "s6", "name": "s6-critical"}}
    assert said({"findings": [{**ours, "kb_id": "readiness-pdb-blocks-drain"}]}, "kubepulse") == "found"


def test_a_refused_target_is_tried_again_with_the_lowest_one(tmp_path: Path) -> None:
    old = live.commands(CONFIG, INPUTS["S11"], "kind-x", tmp_path / "k", tmp_path, 1)
    assert set(old) == {"kubepulse-1", "kube-upgrade-check-1", "kubepreflight-1", "kubepreflight-lowest-1"}
    assert old["kubepreflight-lowest-1"][-5] == "1.25"
    new = live.commands(CONFIG, INPUTS["S6"], "kind-x", tmp_path / "k", tmp_path, 1)
    assert set(new) == {"kubepulse-1", "kube-upgrade-check-1", "kubepreflight-1"}
    assert all("kind-x" in c for name, c in new.items() if not name.startswith("kubepulse"))
    assert not any("apply" in word or "delete" in word for c in old.values() for word in c)


def put(path: Path, doc: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def test_the_tables_of_a_small_run(tmp_path: Path) -> None:
    chosen = [INPUTS["S11"], INPUTS["S6"]]
    resource = {"kind": "DaemonSet", "namespace": "s11", "name": "s11-agent"}
    for item in chosen:
        put(tmp_path / item.id / "done.json", {})
        for moment in item.moments:
            folder = tmp_path / item.id / moment
            refused = item.id == "S11"
            runs = [
                {"name": f"{t}-{n}", "exit": int(refused and t == "kubepreflight")}
                for t in TOOLS
                for n in (1, 2)
            ]
            put(folder / "runs.json", runs)
            for n in (1, 2):
                put(folder / f"kubepulse-{n}.json", {"findings": []})
                put(folder / f"kube-upgrade-check-{n}.json", finding("rtz-k8s-node-skew" if n == 1 else "x"))
                if refused:
                    text = "target Kubernetes version 1.24 is not supported by this KubePreflight build."
                    (folder / f"kubepreflight-{n}.err").write_text(text, encoding="utf-8")
                    put(folder / f"kubepreflight-lowest-{n}.json", finding("NODE-003", resources=[resource]))
                else:
                    put(folder / f"kubepreflight-{n}.json", {"findings": []})
    m = score.analyze(tmp_path, CONFIG, chosen)
    (_, _, first), (_, _, second) = m["planted"]
    assert first["kubepreflight"] == "refused (with its lowest target: found: NODE-003)"
    assert second == dict.fromkeys(TOOLS, "missed")
    assert len(m["absent"]) == 1  # S11 after its control action
    assert ("S11", "before", "kube-upgrade-check") in m["unstable"]
    tables = {t.name: t for t in score.build(m)}
    assert tables["e1-added-summary"].rows[0] == ["E1's scenarios", "taint_added", 1, 0, 0, 0]
    (tmp_path / "S6" / "done.json").unlink()
    with pytest.raises(FileNotFoundError, match="S6 is not scanned"):
        score.analyze(tmp_path, CONFIG, chosen)


def test_the_rule_lists_are_compared_in_both_directions(tmp_path: Path) -> None:
    ours = overlap.our_lists(REPO / "kb")
    assert "batch/v1beta1 CronJob" in ours["api"]
    assert "kubelet --keep-terminated-pod-volumes" in ours["flag"]
    assert "kubelet --pod-infra-container-image" in ours["flag"]  # two entries, by who set the flag
    assert "cephfs" in ours["volume"]
    source = tmp_path / "kube-upgrade-check/catalog"
    rule = {"apiVersion": "batch/v1beta1", "kind": "CronJob", "removedIn": "1.25"}
    put(
        source / "k8s-deprecations/removed-apis.json",
        [rule, {**rule, "kind": "New"}, {**rule, "removedIn": "1.40"}],
    )
    gate = {"condition": "featureGateList", "value": "Old", "source": "componentFlag", "component": "a,b"}
    flag = {"condition": "present", "source": "componentFlag", "component": "a,b", "selectors": ["--x"]}
    put(
        source / "k8s-config-breakers/config-breakers.json",
        [{**gate, "appliesFromVersion": "1.30"}, {**flag, "appliesFromVersion": "1.30"}],
    )
    put(
        source / "k8s-plugins/removed-volume-plugins.json",
        [{"volumeSourceKey": "cephfs", "removedIn": "1.31"}],
    )
    theirs = overlap.upgrade_check_lists(tmp_path / "kube-upgrade-check")
    assert theirs == {
        "api": {"batch/v1beta1 CronJob", "batch/v1beta1 New"},
        "flag": {"a --x", "b --x"},
        "gate": {"Old"},
        "volume": {"cephfs"},
    }
    rows = {r[0]: r[2:] for r in overlap.compared(ours, {"other": theirs})}
    assert rows[overlap.FAMILIES["api"]][1:] == [2, 1, len(ours["api"]) - 1, 1]
