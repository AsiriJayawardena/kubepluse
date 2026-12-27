"""The short evidence for the pick (data-formats §11): what is in it at each level, and what must not be."""

from __future__ import annotations

import copy
import itertools
from typing import Any

import pytest

from fixfixtures import (
    COREFILE,
    World,
    container_of,
    edited,
    incident,
    key_of,
    prepare_case,
    real_kb,
    rollout,
    s1,
    s5,
    s7,
    s8,
    s14,
    world,
)
from incidentfixtures import deployment, record
from kubepulse.fixes.choose import ChooseConfig, Prepared
from kubepulse.fixes.evidence import MAX_TOKENS, estimate_tokens, finding_evidence, in_line, readable
from kubepulse.redaction import Redactor
from kubepulse.remediation.pack import EvidenceLevel
from upgradefixtures import s3, s6, s11

NEW_LABEL = "node-role.kubernetes.io/control-plane"


def item(prepared: Prepared, item_id: str) -> str:
    return next(i.text for i in prepared.evidence.sent if i.id == item_id)


def at(level: EvidenceLevel) -> ChooseConfig:
    return ChooseConfig(level=level)


# ---------------------------------------------------------------- a finding


def test_a_finding_in_four_short_items() -> None:
    prepared = prepare_case(real_kb(s1()))
    assert prepared.evidence.ids == ["F1", "K1", "G1", "R1"]
    first = item(prepared, "F1")
    assert first.startswith(
        "object: BGPPeer peer-with-route-reflectors\nproblem: this object selects nodes by"
    )
    assert "field: spec.peerSelector\nupgrade: 1.23 to 1.24" in first
    assert "nodes_lost: [HOST_1]" in first
    assert item(prepared, "K1").startswith("advice: Before upgrading, make the selector accept the new label")
    assert item(prepared, "K1").count("source: ") == 2
    assert "peerSelector: has(node-role.kubernetes.io/master)" in item(prepared, "G1")
    assert item(prepared, "R1").startswith("Kubernetes v1.24.")
    assert prepared.evidence.metadata["token_estimate"] <= MAX_TOKENS


def test_the_stored_form_has_no_texts() -> None:
    stored = prepare_case(real_kb(s1())).evidence.stored()
    assert [set(i) for i in stored["items"]] == [{"id", "kind", "source"}] * 4
    assert stored["items"][1]["source"] == "kb k8s-1.24-kubeadm-master-label-removed"
    assert stored["metadata"]["r_items"]["index_version"].startswith("rn-")
    assert stored["metadata"]["level"] == "full"


def test_real_names_stay_with_the_items_and_placeholders_go_out() -> None:
    evidence = prepare_case(real_kb(s1())).evidence
    real, sent = evidence.items[0].text, evidence.sent[0].text
    assert "nodes_lost: [cp-1]" in real
    assert "cp-1" not in sent


def test_a_rule_for_any_upgrade_has_no_release_note() -> None:
    for case in (s3(), s6()):
        assert "R1" not in prepare_case(real_kb(case)).evidence.ids


@pytest.mark.parametrize(("case", "answer"), [(s1, NEW_LABEL), (s11, NEW_LABEL)])
def test_the_lowest_level_never_names_the_answer(case: Any, answer: str) -> None:
    """The analyzer's own evidence holds what the knowledge base knows, so it is not there either."""
    prepared = prepare_case(real_kb(case()), at("object"))
    assert prepared.evidence.ids == ["F1", "G1"]
    text = "\n".join(i.text for i in prepared.evidence.items)
    assert answer not in text
    assert "problem:" not in text
    assert "upgrade: 1.23 to 1.24" in text


def test_the_middle_level_has_the_sources_but_no_word_of_ours() -> None:
    case = real_kb(s11())
    prepared = prepare_case(case, at("sources"))
    assert prepared.evidence.ids == ["F1", "K1", "G1", "R1"]
    text = "\n".join(i.text for i in prepared.evidence.items)
    assert f"will add the new taint `{NEW_LABEL}:NoSchedule`" in text  # a quote of the release notes
    assert "advice:" not in text
    assert "problem:" not in text
    assert "operator: Exists, effect: NoSchedule}" not in item(prepared, "K1")


def test_a_small_budget_drops_the_last_items() -> None:
    case = real_kb(s1())
    prepared = prepare_case(case)
    for budget in (700, 420, 200, 60):
        evidence = finding_evidence(
            case.finding, case.entry, case.snapshot, prepared.plan, Redactor(), budget=budget
        )
        assert evidence.ids == ["F1", "K1", "G1", "R1"][: len(evidence.ids)]
        assert evidence.metadata["token_estimate"] <= budget
        assert len(evidence.ids) + len(evidence.metadata["dropped"]) == 4


# ---------------------------------------------------------------- an incident


def test_an_incident_with_the_change_behind_it() -> None:
    prepared = s14().prepare()
    assert prepared.evidence.ids == ["I1", "C1", "G1"]
    assert item(prepared, "I1").startswith(
        "problem: image_pull in Deployment s14/s14-web, 1 pod affected, since"
    )
    change = item(prepared, "C1")
    assert "20 s before the first sign, kubectl-patch changed Deployment s14/s14-web: image web:" in change
    # What the change and the candidate are about comes first.
    assert item(prepared, "G1").splitlines()[1].startswith("spec.template.spec.containers[web].image: ")


def test_the_likely_cause_names_the_item_not_the_record() -> None:
    w = s14()
    w.incident["likely_cause"] = f"The tag does not exist. Likely trigger: change {w.changes[0]['id']}"
    prepared = w.prepare()
    assert "likely cause, by fixed rules: The tag does not exist. Likely trigger: change C1" in item(
        prepared, "I1"
    )
    assert "likely cause" not in item(w.prepare(at("sources")), "I1")
    assert w.prepare(at("sources")).evidence.ids == ["I1", "C1", "G1"]
    assert w.prepare(at("object")).evidence.ids == ["I1", "G1"]


def test_only_changes_that_can_explain_it_are_shown() -> None:
    old = deployment()
    first = edited(old, lambda d: container_of(d).update(image="web:v2"), seconds=5)
    second = edited(first, lambda d: container_of(d).update(image="web:v3"), seconds=10)
    scaled = edited(second, lambda d: d["spec"].update(replicas=5), seconds=12)
    late = edited(scaled, lambda d: container_of(d).update(image="web:v4"), seconds=300)
    steps = [old, first, second, scaled, late]
    records = [record("update", a, b) for a, b in itertools.pairwise(steps)]
    document = incident(
        "image_pull", key_of(old), rule="image_pull.not_found", cause=records[1], linked=records
    )
    prepared = world(document, records, *rollout(old, late, ready=[3, 0])).prepare()
    assert [i for i in prepared.evidence.ids if i[0] == "C"] == ["C1", "C2"]
    assert "web:v2 → web:v3" in item(prepared, "C1")  # the likely cause comes first
    assert "→ web:v2" in item(prepared, "C2")


def test_the_pod_says_why_it_does_not_run() -> None:
    w = s7()
    w.incident["affected"]["pod_keys"] = ["/Pod/s7/s7-mem-1"]
    text = item(w.prepare(), "I1")
    assert "OOMKilled, exit code 137" in text


def test_an_incident_of_the_whole_cluster_has_no_object() -> None:
    prepared = s5().prepare()
    assert prepared.evidence.ids == ["I1", "C1"]
    assert item(prepared, "I1").startswith("problem: network in the whole cluster")


def test_passwords_in_arguments_and_env_values_stay_out() -> None:
    """Neither the evidence nor the list of actions, nor the difference that a fix stores."""
    old = deployment("s8-web", "s8", env=[{"name": "API_KEY", "value": "env-secret"}])
    container_of(old)["args"] = ["--password", "old-secret", "--port=80"]
    new = edited(old, lambda d: container_of(d).update(args=["--password", "new-secret", "--port=81"]))
    change = record("update", old, new)
    document = incident("probe_failure", key_of(new), cause=change, linked=[change])
    w = world(document, [change], *rollout(old, new, ready=[3, 0]))
    prepared = w.prepare()
    (back,) = [c for c in prepared.plan.candidates if c.action == "previous_revision"]
    shown = {e.path.rpartition("/containers/0/")[2]: (e.before, e.after, e.hidden) for e in back.diff}
    assert shown["args/1"] == ("<redacted>", "<redacted>", True)
    assert shown["args/2"] == ("--port=81", "--port=80", False)
    everything = "".join(m["content"] for m in prepared.pick().messages) + str(prepared.plan.to_dict())
    for secret in ("old-secret", "new-secret", "env-secret"):
        assert secret not in everything


# ---------------------------------------------------------------- words


def test_a_field_is_named_the_way_people_write_it() -> None:
    app = deployment()
    assert (
        readable("/spec/template/spec/containers/0/image", app) == "spec.template.spec.containers[web].image"
    )
    assert readable("/spec/template/spec/tolerations/0", app) == "spec.template.spec.tolerations[0]"
    assert readable("/metadata/labels/a~1b", {}) == "metadata.labels[a/b]"


def test_a_value_is_one_line() -> None:
    assert in_line({"key": "a", "effect": "NoSchedule"}) == "{key: a, effect: NoSchedule}"
    assert in_line("two\n  lines") == "two lines"
    assert in_line(3) == "3"
    assert len(in_line(COREFILE * 9)) == 200
    assert estimate_tokens("x" * 32) == 10


def test_the_same_inputs_give_the_same_evidence() -> None:
    w = s8()
    again = World(copy.deepcopy(w.incident), copy.deepcopy(w.changes), copy.deepcopy(w.objects))
    assert w.prepare().evidence == again.prepare().evidence
