"""The cluster map (api.md "Map"): what each part says about itself, and how much of it is sent.

The shapes come from the scenarios: S14 (an image that cannot be pulled), S6 (a budget that holds a
drain), S15 (a node that is off) and S1 (a setting that loses its nodes).
"""

from __future__ import annotations

import gzip
import json
import threading
from typing import Any

import pytest

from incidentfixtures import at, ts
from kubepulse.service.cache import ClusterCache
from kubepulse.service.clustermap import Behind, MapInputs, MapService, build_map, group_nodes, part_pods
from mapfixtures import (
    CANARY,
    RESOURCES,
    budget,
    built,
    cache_of,
    document,
    fill,
    finding,
    incident,
    ingress,
    make_node,
    make_pod,
    make_service,
    named,
    node_set_finding,
    the_map,
    watched,
    webhook,
    workload,
)

WEB = "apps/StatefulSet/shop/web"
PDB = "policy/PodDisruptionBudget/shop/web"


def test_the_memory_saving_form_of_the_cache_gives_the_same_map() -> None:
    """Large-cluster mode keeps less of each object (config.md), but everything the map reads."""
    waits = {"ready": False, "phase": "Pending"}
    objects = [
        make_node("cp-1", role="control-plane", zone="a", pool="system"),
        make_node("worker-1", ready="Unknown"),
        make_node("worker-2", cordoned=True),
        workload("StatefulSet", want=5, have=1),
        make_pod("web-0", "worker-2"),
        make_pod("web-1", "worker-1", ready=False, waiting="CrashLoopBackOff", restarts=7),
        make_pod("web-2", None, **waits, unschedulable="0/3 nodes are available"),
        make_pod("web-3", "worker-1", deleting=True),
        make_pod("etcd-cp-1", "cp-1", app="cp-1", namespace="kube-system", controller=("Node", "v1")),
        make_service(),
        ingress("web", "gone"),
        budget(allowed=0),
        webhook("web"),
    ]
    small, whole = ClusterCache(large=lambda: True), ClusterCache()
    for cache in (small, whole):
        fill(cache, objects)
    maps = [document(build_map(MapInputs(cache=cache, now=at(0)))) for cache in (small, whole)]
    assert maps[0] == maps[1]


# ---------------------------------------------------------------- the scenarios' shapes


def test_s14_an_image_that_cannot_be_pulled() -> None:
    doc = the_map(
        make_node("worker-1"),
        workload("StatefulSet", want=3, have=2),
        make_pod("web-0"),
        make_pod("web-1"),
        make_pod("web-2", ready=False, phase="Pending", waiting="ImagePullBackOff"),
        make_service(),
        incidents=[incident(WEB)],
    )
    pod = named(doc["pods"], "web-2")
    assert (pod["state"], pod["reason"], pod["message"]) == ("failing", "ImagePullBackOff", None)
    assert (pod["app"], pod["node"]) == (WEB, "worker-1")
    [app] = doc["apps"]
    assert (app["attention"], app["status"], app["desired"]) == ("now", "degraded", 3)
    assert (app["pods"]["ready"], app["pods"]["failing"]) == (2, 1)
    assert app["incidents"] == [{"id": "i_0000000000000001", "type": "image_pull", "severity": "high"}]
    [node] = doc["nodes"]
    assert (node["attention"], node["pods"]["failing"]) == ("now", 1)
    [way] = doc["ways"]  # the two others still answer
    assert (way["state"], way["attention"]) == ("ok", None)
    assert way["apps"] == [{"app": WEB, "pods": 3, "ready": 2}]
    assert doc["totals"]["states"]["failing"] == 1


def test_s6_a_budget_holds_the_drain() -> None:
    held = make_pod("web-0", "worker-2")
    agent = make_pod("log-x", "worker-2", app="log", controller=("DaemonSet",), labels={"app": "web"})
    doc = the_map(
        make_node("worker-1"), make_node("worker-2", cordoned=True), held, agent, budget(minAvailable=2)
    )
    pod = named(doc["pods"], "web-0")
    assert (pod["state"], pod["blocked_by"]) == ("blocked", PDB)
    assert named(doc["pods"], "log-x")["state"] == "ready"  # a drain leaves it where it is
    [guard] = doc["guards"]
    assert (guard["state"], guard["allowed"], guard["holds"]) == ("blocking", 0, ["worker-2"])
    assert guard["attention"] == "now"
    node = named(doc["nodes"], "worker-2")
    assert (node["cordoned"], node["attention"], node["pods"]["blocked"]) == (True, "now", 1)
    assert node["pods"]["ready"] == 1
    assert named(doc["apps"], "web")["attention"] == "now"


def test_two_budgets_hold_the_same_pod() -> None:
    """Kubernetes refuses to move such a pod whatever they allow. Both say so, and the pod names one."""
    doc = the_map(
        make_node("worker-1", cordoned=True),
        make_pod("web-0"),
        budget("a", minAvailable=1),
        budget("b", minAvailable=1),
    )
    assert [(g["name"], g["state"], g["allowed"]) for g in doc["guards"]] == [
        ("a", "blocking", 0),
        ("b", "blocking", 0),
    ]
    assert doc["pods"][0]["blocked_by"] == PDB.replace("/web", "/a")


def test_a_budget_that_will_hold_the_next_drain() -> None:
    doc = the_map(make_node("worker-1"), make_pod("web-0"), budget())
    [guard] = doc["guards"]
    assert (guard["state"], guard["holds"], guard["attention"]) == ("none_allowed", [], "next_upgrade")
    assert doc["pods"][0]["state"] == "ready"


@pytest.mark.parametrize("on_its_way", [{"ready": False, "created": -20}, {"deleting": True}])
def test_a_drain_that_goes_well_is_no_problem(on_its_way: dict[str, Any]) -> None:
    """The budget says no while a replacement starts or a pod leaves. That passes by itself."""
    doc = the_map(
        make_node("worker-1"),
        make_node("worker-2", cordoned=True),
        make_pod("web-0", "worker-2"),
        make_pod("web-1", "worker-1", **on_its_way),
        budget(allowed=0),
    )
    [guard] = doc["guards"]
    assert (guard["state"], guard["attention"], guard["holds"]) == ("none_now", None, [])
    assert named(doc["pods"], "web-0")["state"] == "ready"
    assert named(doc["nodes"], "worker-2")["attention"] is None


def test_a_replacement_that_fails_does_hold_the_drain() -> None:
    doc = the_map(
        make_node("worker-1"),
        make_node("worker-2", cordoned=True),
        make_pod("web-0", "worker-2"),
        make_pod("web-1", "worker-1", ready=False, waiting="CrashLoopBackOff"),
        budget(allowed=0),
    )
    assert (doc["guards"][0]["state"], doc["guards"][0]["holds"]) == ("blocking", ["worker-2"])
    assert named(doc["pods"], "web-0")["blocked_by"] == PDB


def test_s15_a_node_that_is_off() -> None:
    doc = the_map(
        make_node("worker-1"),
        make_node("worker-3", ready="Unknown"),
        make_pod("web-0", "worker-3", ready=False),
        make_pod("web-1", "worker-3", deleting=True, ready=False),
        agent={"worker-1": "reporting", "worker-3": "silent"}.__getitem__,
        incidents=[incident("/Node//worker-3", type="node_down", severity="critical")],
    )
    node = named(doc["nodes"], "worker-3")
    assert (node["ready"], node["agent"], node["attention"]) == (False, "silent", "now")
    assert (node["pods"]["not_ready"], node["pods"]["leaving"], node["open_incidents"]) == (1, 1, 1)
    assert named(doc["nodes"], "worker-1")["attention"] is None
    assert (doc["totals"]["nodes"], doc["totals"]["nodes_ready"]) == (2, 1)


def test_s1_a_setting_loses_its_nodes() -> None:
    peer = "crd.projectcalico.org/BGPPeer//peer-with-rr"
    selector = "has(node-role.kubernetes.io/master)"
    doc = the_map(make_node("cp-1"), findings=[node_set_finding(peer, ["cp-1"], [], selector=selector)])
    assert doc["selections"] == [
        {
            "object": peer,
            "kind": "BGPPeer",
            "namespace": "",
            "name": "peer-with-rr",
            "field": "spec.nodeSelector",
            "selector": selector,
            "taint": None,
            "target_version": "1.24",
            "before": ["cp-1"],
            "after": [],
            "before_count": 1,
            "after_count": 0,
            "attention": "next_upgrade",
            "finding": {"id": "f_0000000000000001", "kb_id": "kb-1", "severity": "critical"},
        }
    ]
    assert doc["totals"]["elsewhere"] == {"findings": 0, "incidents": 0}  # it is on the map


def test_a_taint_that_a_workload_does_not_tolerate_belongs_to_the_app() -> None:
    names = [f"cp-{n:03d}" for n in range(300)]
    key = "apps/DaemonSet/shop/web"
    doc = the_map(
        make_node("cp-1"),
        workload("DaemonSet"),
        findings=[node_set_finding(key, names, names[:10], taint="control-plane:NoSchedule")],
    )
    [row] = doc["selections"]
    assert (row["object"], row["taint"]) == (key, "control-plane:NoSchedule")
    assert (len(row["before"]), row["before_count"], row["after_count"]) == (200, 300, 10)
    [app] = doc["apps"]
    assert (app["open_findings"], app["attention"]) == (1, "next_upgrade")


def test_no_secret_no_value_and_no_message_of_a_container() -> None:
    doc = the_map(
        make_node("worker-1"),
        workload("StatefulSet"),
        make_pod("web-0", ready=False, waiting="CreateContainerConfigError"),
        make_pod("web-1", ready=False, exit_code=1),
        make_pod("web-2", ready=False),
        make_service(),
        ingress("web"),
        budget(),
        webhook("web"),
    )
    text = json.dumps(doc)
    assert CANARY not in text
    assert "secret" not in text.lower()
    assert "registry/" not in text  # images are not part of the map


def test_the_schedulers_message_is_scrubbed_and_short() -> None:
    message = "0/3 nodes are available: token=" + "abcdefgh12345678" + ", " + "x" * 600
    doc = the_map(make_pod("web-0", None, ready=False, phase="Pending", unschedulable=message))
    [pod] = doc["pods"]
    assert (pod["state"], pod["reason"], pod["node"]) == ("unschedulable", "Unschedulable", None)
    assert pod["message"].startswith("0/3 nodes are available")
    assert "abcdefgh12345678" not in pod["message"]
    assert len(pod["message"]) <= 300


# ---------------------------------------------------------------- pods


@pytest.mark.parametrize(
    ("pod", "state", "reason"),
    [
        ({}, "ready", None),
        ({"deleting": True, "ready": False, "waiting": "CrashLoopBackOff"}, "leaving", None),
        ({"ready": False, "waiting": "ErrImagePull"}, "failing", "ErrImagePull"),
        ({"ready": False, "waiting": "CrashLoopBackOff", "init": True}, "failing", "CrashLoopBackOff"),
        ({"ready": False, "exit_code": 137}, "failing", "Error"),
        ({"ready": False, "exit_code": 0}, "not_ready", "ContainersNotReady"),
        ({"ready": True, "exit_code": 0, "init": True}, "ready", None),
        ({"ready": False, "waiting": "ContainerCreating", "created": -30}, "starting", "ContainerCreating"),
        ({"ready": False, "created": -299}, "starting", "ContainersNotReady"),
        ({"ready": False, "created": -300}, "not_ready", "ContainersNotReady"),
        ({"ready": False, "waiting": "PodInitializing"}, "not_ready", "PodInitializing"),
    ],
)
def test_the_state_of_a_pod(pod: dict[str, Any], state: str, reason: str | None) -> None:
    doc = the_map(make_node("worker-1"), make_pod("web-0", **pod))
    [row] = doc["pods"]
    assert (row["state"], row["reason"]) == (state, reason)
    needs = state in ("failing", "not_ready")
    assert doc["apps"][0]["attention"] == ("now" if needs else None)
    assert doc["totals"]["states"][state] == 1


def test_a_finished_pod_is_only_counted() -> None:
    doc = the_map(
        make_node("worker-1"),
        make_pod("web-0"),
        make_pod("web-old", phase="Succeeded", ready=False),
        make_pod("alone", phase="Failed", ready=False, controller=None),
    )
    assert [p["name"] for p in doc["pods"]] == ["web-0"]
    assert (doc["totals"]["pods"], doc["totals"]["states"]["finished"]) == (1, 2)
    assert [a["name"] for a in doc["apps"]] == ["web"]
    assert doc["apps"][0]["pods"]["finished"] == 1
    assert doc["nodes"][0]["pods"]["finished"] == 2


def test_restarts_and_age_of_a_pod() -> None:
    [pod] = the_map(make_pod("web-0", restarts=4))["pods"]
    assert (pod["restarts"], pod["created_at"]) == (4, "2026-12-17T09:00:00Z")


# ---------------------------------------------------------------- apps


def test_pods_belong_to_the_top_of_their_chain() -> None:
    doc = the_map(
        workload("Deployment", "api"),
        workload("ReplicaSet", "api-5f7d", controller=("Deployment", "api")),
        make_pod("api-5f7d-x", app="api-5f7d", controller=("ReplicaSet",)),
        workload("CronJob", "nightly", schedule="0 3 * * *", status={}),
        workload("Job", "nightly-1", controller=("CronJob", "nightly", "batch/v1"), status={"active": 1}),
        make_pod("nightly-1-x", app="nightly-1", controller=("Job", "batch/v1")),
        make_pod("by-hand", controller=None),
    )
    assert {p["name"]: p["app"] for p in doc["pods"]} == {
        "api-5f7d-x": "apps/Deployment/shop/api",
        "nightly-1-x": "batch/CronJob/shop/nightly",
        "by-hand": "/Pod/shop/by-hand",
    }
    assert [(a["name"], a["kind"], a["status"], a["desired"]) for a in doc["apps"]] == [
        ("api", "Deployment", "available", 1),
        ("by-hand", "Pod", None, None),
        ("nightly", "CronJob", "scheduled", None),
    ]


def test_the_copies_of_a_static_pod_are_one_app() -> None:
    copies = [
        make_pod(
            f"kube-apiserver-{n}", n, namespace="kube-system", app=n, controller=("Node", "v1"), labels={}
        )
        for n in ("cp-1", "cp-2")
    ]
    doc = the_map(make_node("cp-1"), make_node("cp-2"), *copies)
    [app] = doc["apps"]
    assert (app["key"], app["name"], app["kind"]) == (
        "/Pod/kube-system/kube-apiserver",
        "kube-apiserver",
        "Pod",
    )
    assert (app["static"], app["system"], app["pods"]["ready"]) == (True, True, 2)


def test_jobs_that_are_done_are_only_counted() -> None:
    def job(name: str, condition: str) -> dict[str, Any]:
        return workload("Job", name, status={"conditions": [{"type": condition, "status": "True"}]})

    doc = the_map(job("migrate", "Complete"), job("import", "Failed"))
    assert doc["totals"]["finished_jobs"] == 1
    [app] = doc["apps"]
    assert (app["name"], app["status"], app["attention"]) == ("import", "failed", "now")


def nightly_run(number: int, condition: str | None) -> dict[str, Any]:
    status = {"conditions": [{"type": condition, "status": "True"}]} if condition else {"active": 1}
    job = workload("Job", f"run-{number}", controller=("CronJob", "nightly", "batch/v1"), status=status)
    job["metadata"]["creationTimestamp"] = ts(number)
    return job


@pytest.mark.parametrize(
    ("runs", "suspend", "status", "attention", "jobs"),
    [
        ([], False, "scheduled", None, []),
        ([None], False, "scheduled", None, [1]),
        (["Failed", "Complete"], False, "scheduled", None, [1]),
        (["Complete", "Failed"], False, "failed", "now", [2]),
        (["Complete", "Failed", None], False, "failed", "now", [2, 3]),  # the next run has not ended
        (["Failed"], True, "suspended", None, [1]),
    ],
)
def test_a_scheduled_job_fails_with_its_last_run(
    runs: list[str | None], suspend: bool, status: str, attention: Any, jobs: list[int]
) -> None:
    """Seen in the review of 2026-12-28: its own object never says that its runs fail."""
    listed = [nightly_run(n, condition) for n, condition in enumerate(runs, start=1)]
    doc = the_map(workload("CronJob", "nightly", suspend=suspend), *reversed(listed))
    [app] = doc["apps"]
    assert (app["key"], app["status"], app["attention"]) == ("batch/CronJob/shop/nightly", status, attention)
    assert app["workloads"] == [f"batch/Job/shop/run-{n}" for n in jobs]


def test_an_operators_own_resource_has_the_status_of_what_it_runs() -> None:
    top = ("Postgres", "orders", "db.example/v1")
    doc = the_map(
        workload("StatefulSet", "orders-a", want=2, have=2, controller=top),
        workload("StatefulSet", "orders-b", want=2, have=1, controller=top),
        make_pod("orders-a-0", app="orders-a"),
        make_pod("alone-0", app="alone", controller=("Kafka", "kafka.example/v1")),
    )
    alone, orders = doc["apps"]
    assert (orders["key"], orders["kind"]) == ("db.example/Postgres/shop/orders", "Postgres")
    assert (orders["status"], orders["desired"], orders["attention"]) == ("degraded", 4, "now")
    assert orders["workloads"] == ["apps/StatefulSet/shop/orders-a", "apps/StatefulSet/shop/orders-b"]
    assert alone["workloads"] == []
    assert (alone["status"], alone["desired"], alone["pods"]["ready"]) == (None, None, 1)


@pytest.mark.parametrize(
    ("pod", "attention"), [({}, "now"), ({"ready": False, "created": -10}, None), ({"deleting": True}, None)]
)
def test_missing_pods_are_a_problem_unless_some_are_on_their_way(pod: dict[str, Any], attention: Any) -> None:
    doc = the_map(workload("StatefulSet", want=3, have=1), make_pod("web-0", **pod))
    assert (doc["apps"][0]["status"], doc["apps"][0]["attention"]) == ("degraded", attention)


def test_parts_of_the_system_are_marked() -> None:
    doc = the_map(
        workload("DaemonSet", "kube-proxy", namespace="kube-system"),
        workload("Deployment", "kubepulse-core", namespace="watch"),
        make_pod("cni-x", namespace="net", app="cni", priority="system-node-critical"),
        make_pod("web-0", priority="high-priority"),
        own_namespaces=frozenset({"watch"}),
    )
    assert {a["name"]: a["system"] for a in doc["apps"]} == {
        "kube-proxy": True,
        "cni": True,
        "web": False,
        "kubepulse-core": True,
    }


# ---------------------------------------------------------------- ways to an app


@pytest.mark.parametrize(
    ("service", "pods", "state", "attention"),
    [
        ({}, [{}], "ok", None),
        ({}, [{"ready": False}], "no_ready_pods", "now"),
        ({}, [{"deleting": True}], "no_ready_pods", "now"),
        ({}, [{"ready": False, "created": -10}], "no_ready_pods", None),
        ({}, [], "no_pods", None),
        ({}, [{"phase": "Succeeded"}], "no_pods", None),
        ({"app": None}, [{}], "no_selector", None),
        ({"type": "ExternalName"}, [{}], "no_selector", None),
    ],
)
def test_the_state_of_a_service(service: Any, pods: list[Any], state: str, attention: Any) -> None:
    doc = the_map(make_service(**service), *(make_pod(f"web-{n}", **p) for n, p in enumerate(pods)))
    [way] = doc["ways"]
    assert (way["state"], way["attention"], way["type"]) == (
        state,
        attention,
        service.get("type", "ClusterIP"),
    )


def test_an_ingress_and_the_services_behind_it() -> None:
    doc = the_map(
        ingress("web", "gone", hosts=[f"{n}.example" for n in range(7)]),
        make_service("web"),
        make_service("empty", "empty"),
        make_service("unused", "unused"),
        make_pod("web-0"),
    )
    front = named(doc["ways"], "front")
    assert front["services"] == ["/Service/shop/web"]
    assert front["missing"] == ["/Service/shop/gone"]
    assert (front["state"], front["attention"], len(front["hosts"])) == ("missing_service", "now", 5)
    assert named(doc["ways"], "unused")["attention"] is None  # nobody asks for it

    doc = the_map(ingress("empty"), make_service("empty", "empty"))
    assert named(doc["ways"], "front")["state"] == "no_ready_pods"
    assert named(doc["ways"], "empty")["attention"] == "now"

    old = ingress()
    old["apiVersion"] = "networking.k8s.io/v1beta1"
    old["spec"] = {"backend": {"serviceName": "web", "servicePort": 80}}
    front = named(the_map(old, make_service(), make_pod("web-0"))["ways"], "front")
    assert (front["services"], front["state"], front["hosts"]) == (["/Service/shop/web"], "ok", [])


# ---------------------------------------------------------------- guards


@pytest.mark.parametrize(
    ("hook", "nodes", "state", "attention"),
    [
        (webhook("web"), ["worker-1", "worker-2"], "ok", None),
        (webhook("web"), ["worker-1", "worker-1"], "one_node", "next_upgrade"),
        (webhook("web"), ["worker-1"], "one_pod", "next_upgrade"),
        (webhook("web", groups=("shop.example",)), ["worker-1"], "one_pod", None),
        (webhook("web"), [], "down", "now"),
        (webhook("gone"), ["worker-1"], "down", "now"),
        (webhook("web", "gone"), ["worker-1"], "down", "now"),
        (webhook("web", policy="Ignore"), [], "ok", None),
        (webhook("web", policy=None), ["worker-1"], "one_pod", "next_upgrade"),
        (webhook(url="https://policy.example"), [], "outside", None),
    ],
)
def test_the_state_of_a_webhook(hook: Any, nodes: list[str], state: str, attention: Any) -> None:
    pods = [make_pod(f"web-{n}", node) for n, node in enumerate(nodes)]
    [guard] = the_map(hook, make_service(), *pods)["guards"]
    assert (guard["state"], guard["attention"], guard["allowed"]) == (state, attention, None)
    assert guard["fail_closed"] is (state != "ok" or bool(nodes))


def test_a_webhook_without_a_known_backend() -> None:
    [guard] = the_map(webhook("web"), make_service(app=None))["guards"]
    assert (guard["state"], guard["services"]) == ("unknown", ["/Service/shop/web"])


@pytest.mark.parametrize(
    ("limits", "pods", "state", "allowed"),
    [
        ({"maxUnavailable": 1}, 2, "ok", 1),
        ({"maxUnavailable": "50%"}, 3, "ok", 2),
        ({"minAvailable": 2}, 2, "none_allowed", 0),
        ({"minAvailable": 1}, 0, "no_pods", 0),
        ({"minAvailable": "half"}, 1, "unknown", None),
    ],
)
def test_the_state_of_a_budget(limits: Any, pods: int, state: str, allowed: int | None) -> None:
    doc = the_map(budget(**limits), *(make_pod(f"web-{n}") for n in range(pods)))
    [guard] = doc["guards"]
    assert (guard["state"], guard["allowed"]) == (state, allowed)
    assert guard["apps"] == ([{"app": WEB, "pods": pods, "ready": pods}] if pods else [])


def test_an_empty_selector_selects_nothing_in_the_old_budget_version() -> None:
    old, new = budget(), budget()
    for obj in (old, new):
        obj["spec"]["selector"] = {}
    old["apiVersion"] = "policy/v1beta1"
    assert the_map(old, make_pod("web-0"))["guards"][0]["state"] == "no_pods"
    assert the_map(new, make_pod("web-0"))["guards"][0]["state"] == "none_allowed"


# ---------------------------------------------------------------- the store and the upgrade


def test_findings_and_incidents_go_to_the_part_they_are_about() -> None:
    doc = the_map(
        make_node("cp-1", role="control-plane"),
        workload("Deployment", "api"),
        workload("ReplicaSet", "api-5f7d", controller=("Deployment", "api")),
        make_pod("api-5f7d-x", app="api-5f7d", controller=("ReplicaSet",)),
        make_service(),
        budget(),
        findings=[
            finding("apps/ReplicaSet/shop/api-5f7d", "low", 1),
            finding("/Pod/shop/api-5f7d-x", "critical", 2),
            finding("apps/Deployment/shop/api", "medium", 3),
            finding("apps/Deployment/shop/api", "high", 4),
            finding("/Service/shop/web", "low", 5),
            finding(PDB, "medium", 6),
            finding("/ConfigMap/shop/settings", "high", 7),
            finding("/Node//cp-1", "info", 8),
        ],
        incidents=[
            incident("/Node/kube-system/cp-1", 1),  # how a static pod's incident names it
            incident("", 2, type="network"),
            incident("apps/Deployment/shop/gone", 3),
        ],
    )
    [api] = doc["apps"]
    assert api["open_findings"] == 4
    assert [f["severity"] for f in api["findings"]] == ["critical", "high", "medium"]
    assert api["attention"] == "next_upgrade"
    assert (doc["ways"][0]["open_findings"], doc["ways"][0]["attention"]) == (1, None)  # only low
    assert doc["guards"][0]["findings"][0]["kb_id"] == "kb-6"
    [node] = doc["nodes"]
    assert (node["open_findings"], node["open_incidents"], node["attention"]) == (1, 1, "now")
    assert doc["incidents"] == [{"id": "i_0000000000000002", "type": "network", "severity": "high"}]
    assert doc["totals"]["elsewhere"] == {"findings": 1, "incidents": 1}


def test_how_far_an_upgrade_has_come() -> None:
    doc = the_map(
        make_node("cp-1"),
        make_node("worker-1"),
        make_node("worker-2", cordoned=True),
        make_node("worker-3"),
        make_node("new-1"),
        rollout=watched(["cp-1"], ["worker-1", "worker-2", "worker-3"]),
        steps=[{"kind": "node_upgrade", "node": "worker-1"}, {"kind": "node_drain", "node": "worker-2"}],
    )
    assert {n["name"]: n["upgrade"] for n in doc["nodes"]} == {
        "cp-1": "upgraded",
        "worker-1": "upgrading",
        "worker-2": "draining",
        "worker-3": "waiting",
        "new-1": None,
    }
    assert doc["upgrade"] == {
        "rollout_id": "r_0000000000000001",
        "from_version": "1.34",
        "to_version": "1.35",
        "started_at": "2026-12-17T09:45:00Z",
        "upgraded": 1,
        "pending": 3,
        "action": "continue",
    }
    assert the_map(make_node("cp-1"))["upgrade"] is None


def test_where_a_node_is_and_what_is_wrong_with_it() -> None:
    raw = make_node("a", zone="eu-1", pool="fast", role="master")
    raw["status"]["conditions"] += [
        {"type": "DiskPressure", "status": "True"},
        {"type": "PIDPressure", "status": "False"},
        {"type": "NetworkUnavailable", "status": "True"},
        {"type": "FrequentKubeletRestart", "status": "True"},
    ]
    [node] = the_map(raw)["nodes"]
    assert (node["zone"], node["pool"], node["control_plane"]) == ("eu-1", "fast", True)
    assert (node["version"], node["conditions"]) == ("v1.34.2", ["DiskPressure", "NetworkUnavailable"])
    assert node["attention"] == "now"


# ---------------------------------------------------------------- how much is sent


def crowd(nodes: int, per_node: int = 1, **pod: Any) -> list[dict[str, Any]]:
    """Nodes in three zones and two pools, with healthy pods and one broken pod on the last node."""
    out: list[dict[str, Any]] = []
    for n in range(nodes):
        name = f"n-{n:04d}"
        out.append(make_node(name, zone=f"z{n % 3}", pool=f"p{n % 2}"))
        out += [
            make_pod(f"{name}-{i}", name, app=f"app-{n % 40}", controller=("StatefulSet",), **pod)
            for i in range(per_node)
        ]
    broken = make_pod("broken-0", f"n-{nodes - 1:04d}", app="broken", ready=False, waiting="ErrImagePull")
    return [*out, broken]


def test_every_pod_up_to_60_nodes() -> None:
    doc = the_map(*crowd(60))
    assert (doc["level"], len(doc["nodes"]), len(doc["pods"])) == ("pods", 60, 61)
    assert set(doc["omitted"].values()) == {0}


@pytest.mark.parametrize(("nodes", "per_node"), [(61, 1), (30, 51)])
def test_above_that_every_node_and_the_pods_that_need_somebody(nodes: int, per_node: int) -> None:
    doc = the_map(*crowd(nodes, per_node))
    assert (doc["level"], len(doc["nodes"]), doc["groups"]) == ("nodes", nodes, [])
    assert [p["name"] for p in doc["pods"]] == ["broken-0"]
    assert doc["omitted"]["pods"] == nodes * per_node
    assert doc["totals"]["pods"] == nodes * per_node + 1


def test_above_500_nodes_groups() -> None:
    result = built(*crowd(501), rollout=watched(["n-0000", "n-0006"], []))
    doc = document(result)
    assert doc["level"] == "groups"
    assert [n["name"] for n in doc["nodes"]] == ["n-0500"]  # the one with the broken pod
    assert doc["omitted"]["nodes"] == 500
    assert [g["key"] for g in doc["groups"]] == ["z0/p0", "z0/p1", "z1/p0", "z1/p1", "z2/p0", "z2/p1"]
    first = doc["groups"][0]
    assert (first["zone"], first["pool"], first["upgraded"]) == ("z0", "p0", 2)
    assert (first["nodes"], first["nodes_ready"], first["pods"], first["cordoned"]) == (84, 84, 84, 0)
    assert first["versions"] == {"v1.34.2": 84}
    assert sum(g["attention_nodes"] for g in doc["groups"]) == 1
    rows = group_nodes(result, "z2/p0")
    assert (len(rows), rows[0]["name"], rows[1]["name"]) == (84, "n-0500", "n-0002")  # the problem first
    assert group_nodes(result, "z9/p9") == []


def test_a_node_without_zone_and_pool_has_a_group_too() -> None:
    nodes = [make_node(f"n-{n:03d}") for n in range(501)]
    [group] = the_map(*nodes)["groups"]
    assert (group["key"], group["zone"], group["pool"], group["upgraded"]) == ("/", None, None, None)


def test_over_a_limit_the_problems_come_first() -> None:
    apps = [workload("Deployment", f"app-{n:04d}") for n in range(700)]
    late = workload("Deployment", "zz-broken", want=2, have=1)
    busy = [make_pod(f"yy-{n}", app="yy-busy") for n in range(3)]
    doc = the_map(*apps, late, *busy, *(make_node(f"n-{n:02d}") for n in range(61)))
    names = [a["name"] for a in doc["apps"]]
    assert (doc["level"], len(names), doc["omitted"]["apps"]) == ("nodes", 500, 202)
    assert names == sorted(names)
    assert names[-2:] == ["yy-busy", "zz-broken"]


def test_one_broken_pod_of_each_app_comes_before_the_second_of_any() -> None:
    many = [make_pod(f"a-{n:03d}", app="a", ready=False, waiting="ErrImagePull") for n in range(400)]
    one = make_pod("z-0", app="z", ready=False, waiting="ErrImagePull")
    doc = the_map(*many, one, *(make_node(f"n-{n:02d}") for n in range(61)))
    names = [p["name"] for p in doc["pods"]]
    assert (len(names), names[-1], doc["omitted"]["pods"]) == (300, "z-0", 101)


# ---------------------------------------------------------------- the pods of one part


def test_the_pods_of_a_node_or_an_app() -> None:
    cache = cache_of(
        make_node("worker-1"),
        make_node("worker-2", cordoned=True),
        make_pod("web-0", "worker-1"),
        make_pod("web-1", "worker-2"),
        make_pod("web-2", "worker-1", ready=False, waiting="ErrImagePull"),
        make_pod("web-3", "worker-1", phase="Succeeded"),
        make_pod("other-0", "worker-1", namespace="aaa", app="other"),
        budget(allowed=0),
    )
    result = build_map(MapInputs(cache=cache, now=at(0)))
    on_node = part_pods(cache, result, now=at(0), node="worker-1")
    assert [p["name"] for p in on_node] == ["web-2", "other-0", "web-0"]
    of_app = part_pods(cache, result, now=at(0), app=WEB)
    assert [(p["name"], p["state"]) for p in of_app] == [
        ("web-1", "blocked"),
        ("web-2", "failing"),
        ("web-0", "ready"),
    ]
    assert of_app[0] == named(document(result)["pods"], "web-1")
    assert part_pods(cache, result, now=at(0), node="gone") == []
    assert part_pods(cache, result, now=at(0), app="nonsense") == []


# ---------------------------------------------------------------- what core could not read


def test_what_is_not_read_yet_or_cannot_be_read_is_said() -> None:
    cache = ClusterCache()
    for resource in RESOURCES:
        cache.register(resource)
    cache.discovered = True
    doc = document(build_map(MapInputs(cache=cache, now=at(0))))
    assert (doc["synced"], doc["unread"], doc["apps"]) == (False, [], [])
    for resource in RESOURCES:
        if resource.kind != "Ingress":
            cache.replace(resource.name, [])
    cache.mark_failed("ingresses.networking.k8s.io", "403 forbidden")
    doc = document(build_map(MapInputs(cache=cache, now=at(0))))
    assert (doc["synced"], doc["unread"]) == (True, ["ingresses.networking.k8s.io"])


def test_without_the_services_none_is_said_to_be_missing() -> None:
    doc = the_map(ingress("web", "api"), webhook("web"), make_pod("web-0"), refused=["services"])
    [front], [guard] = doc["ways"], doc["guards"]
    assert doc["unread"] == ["services"]
    assert (front["state"], front["missing"], front["attention"]) == ("unknown", [], None)
    assert front["services"] == ["/Service/shop/api", "/Service/shop/web"]
    assert (guard["state"], guard["attention"], guard["apps"]) == ("unknown", None, [])


def test_without_the_pods_nothing_is_said_to_be_empty() -> None:
    parts = [
        make_service(),
        make_service("elsewhere", None),
        ingress("web"),
        budget(allowed=0),
        webhook("web"),
    ]
    doc = the_map(*parts, refused=["pods"])
    states = {(p["kind"], p["name"]): p["state"] for p in [*doc["ways"], *doc["guards"]]}
    assert states.pop(("Service", "elsewhere")) == "no_selector"
    assert (len(states), set(states.values())) == (4, {"unknown"})
    assert {p["attention"] for p in [*doc["ways"], *doc["guards"]]} == {None}
    assert {g["allowed"] for g in doc["guards"]} == {None}

    # What does not exist is still missing.
    doc = the_map(ingress("gone"), webhook("gone"), refused=["pods"])
    assert [(p["state"], p["attention"]) for p in [*doc["ways"], *doc["guards"]]] == [
        ("missing_service", "now"),
        ("down", "now"),
    ]


def test_what_is_not_listed_yet_is_unknown_too() -> None:
    cache = ClusterCache()
    for resource in RESOURCES:
        cache.register(resource)
    cache.replace("ingresses.networking.k8s.io", [ingress("web")])
    cache.discovered = True
    doc = document(build_map(MapInputs(cache=cache, now=at(0))))
    assert (doc["synced"], doc["ways"][0]["state"], doc["ways"][0]["attention"]) == (False, "unknown", None)


# ---------------------------------------------------------------- when core cannot follow the cluster


@pytest.mark.parametrize(
    ("behind", "said", "pod"),
    [
        (None, None, "not_ready"),
        (Behind(at(0)), {"since": ts(0), "all": True, "resources": []}, "starting"),
        (Behind(at(0), ("pods",)), {"since": ts(0), "all": False, "resources": ["pods"]}, "starting"),
        (Behind(at(0), ("nodes",)), {"since": ts(0), "all": False, "resources": ["nodes"]}, "not_ready"),
    ],
)
def test_the_map_says_since_when_it_shows_the_past(behind: Behind | None, said: Any, pod: str) -> None:
    """15 minutes later by core's clock. A pod that was starting then is not late for that."""
    young = make_pod("web-0", ready=False, created=-10)
    now = built(young, now=900, behind=behind)
    doc = document(now)
    assert (doc["behind"], doc["pods"][0]["state"]) == (said, pod)
    [row] = part_pods(cache_of(young), now, now=at(900), app=WEB)
    assert row["state"] == pod


def test_a_lost_api_server_changes_the_revision_once() -> None:
    revisions = [
        built(make_pod("web-0"), now=now, behind=behind).answer.revision
        for now, behind in ((0, None), (20, Behind(at(0))), (600, Behind(at(0))))
    ]
    assert revisions[0] != revisions[1] == revisions[2]


def test_a_kind_the_cluster_does_not_have_is_not_missing() -> None:
    cache = ClusterCache()
    cache.register(RESOURCES[0])
    cache.replace("pods", [make_pod("web-0")])
    cache.discovered = True
    doc = document(build_map(MapInputs(cache=cache, now=at(0))))
    assert (doc["synced"], doc["unread"], len(doc["pods"])) == (True, [], 1)


def test_the_totals_count_what_needs_somebody_beyond_the_limits_too() -> None:
    fronts = [ingress("gone") for _ in range(205)]
    for number, front in enumerate(fronts):
        front["metadata"]["name"] = f"front-{number:03d}"
    nodes = [make_node(f"n-{number:02d}", cordoned=number == 0) for number in range(61)]
    spare = [make_pod(f"spare-{n}", f"n-0{n + 1}", app="spare") for n in range(2)]
    doc = the_map(
        *nodes,
        *fronts,
        make_pod("web-0", "n-00"),
        budget(allowed=0),
        *spare,
        budget("spare", "spare", allowed=0),
        findings=[node_set_finding("apps/DaemonSet/shop/agent", ["n-01"], [])],
    )
    assert (doc["level"], len(doc["ways"]), doc["omitted"]["ways"]) == ("nodes", 200, 5)
    # The pod that cannot be moved counts, and not its node, its app and its budget as well.
    counted = {"pods": 1, "nodes": 0, "apps": 0, "ways": 205, "guards": 0, "next_upgrade": 2}
    assert doc["totals"]["attention"] == counted


def test_the_totals_count_what_is_wrong_with_a_part_itself() -> None:
    doc = the_map(
        make_node("n-1", ready="Unknown"),
        make_node("n-2"),
        make_pod("api-0", "n-2", app="api", ready=False, waiting="CrashLoopBackOff"),
        workload("StatefulSet", "db", want=2, have=1),
        webhook("gone"),
    )
    counted = {"pods": 1, "nodes": 1, "apps": 1, "ways": 0, "guards": 1, "next_upgrade": 0}
    assert doc["totals"]["attention"] == counted


# ---------------------------------------------------------------- one answer for many


class Source:
    """The cluster behind a `MapService`, with a clock and a count of the builds."""

    def __init__(self) -> None:
        self.cache = cache_of(make_node("worker-1"), make_pod("web-0"))
        self.now = 0.0
        self.builds = 0
        self.large = False
        self.cost = 0.1
        self.gate = threading.Event()
        self.gate.set()
        self.failure: Exception | None = None
        self.map = MapService(self.inputs, large=lambda: self.large, clock=lambda: self.now)

    def inputs(self) -> MapInputs:
        self.gate.wait(10)
        self.builds += 1
        self.now += self.cost
        if self.failure is not None:
            raise self.failure
        return MapInputs(cache=self.cache, now=at(self.now))


def test_an_answer_is_used_again_for_a_while() -> None:
    source = Source()
    first = source.map.current().result(10)
    source.now += 1.9
    assert source.map.current().result(10) is first
    assert source.builds == 1
    source.now += 0.2
    again = source.map.current().result(10)
    assert source.builds == 2
    assert again.answer is first.answer  # nothing changed, so the answer and its time stay
    source.cache.replace("pods", [make_pod("web-0", deleting=True)])
    source.now += 2.1
    changed = source.map.current().result(10)
    assert changed.answer.revision != first.answer.revision
    source.map.close()


@pytest.mark.parametrize(
    ("cost", "large", "reused_s"), [(0.1, False, 2), (0.8, False, 8), (9, False, 15), (0.1, True, 15)]
)
def test_a_slow_build_is_repeated_less_often(cost: float, large: bool, reused_s: float) -> None:
    source = Source()
    source.cost, source.large = cost, large
    source.map.current().result(10)
    source.now += reused_s - 0.05
    source.map.current().result(10)
    assert source.builds == 1
    source.now += 0.1
    source.map.current().result(10)
    assert source.builds == 2
    source.map.close()


def test_requests_that_come_during_a_build_share_it() -> None:
    source = Source()
    source.gate.clear()
    waiting = [source.map.current() for _ in range(5)]
    assert not any(f.done() for f in waiting)
    source.gate.set()
    assert len({id(f.result(10)) for f in waiting}) == 1
    assert source.builds == 1
    source.map.close()


def test_a_build_that_fails_is_tried_again() -> None:
    source = Source()
    source.failure = RuntimeError("the store is away")
    with pytest.raises(RuntimeError, match="away"):
        source.map.current().result(10)
    source.failure = None
    assert document(source.map.current().result(10))["totals"]["pods"] == 1
    source.map.close()


def test_the_revision_says_when_the_content_changed() -> None:
    one, same, other = (
        built(make_pod("web-0"), now=0).answer,
        built(make_pod("web-0"), now=60).answer,
        built(make_pod("web-1"), now=0).answer,
    )
    assert one.revision == same.revision != other.revision
    head = json.loads(one.body)
    assert (head["revision"], head["generated_at"]) == (one.revision, "2026-12-17T10:00:00Z")
    assert gzip.decompress(one.compressed) == one.body
    assert one.compressed is one.compressed  # done once


def test_rows_that_are_not_in_the_answer_are_never_old() -> None:
    """At level `groups` a healthy node is only counted. Its pods can change without a new revision."""
    source = Source()
    nodes = [make_node(f"n-{n:03d}", zone="z", pool="p") for n in range(501)]
    source.cache = cache_of(*nodes, make_pod("web-0", "n-001"), make_pod("web-1", "n-002"))
    first = source.map.current().result(10)
    source.cache = cache_of(*nodes, make_pod("web-0", "n-001"), make_pod("web-1", "n-001"))
    source.now += 60
    again = source.map.current().result(10)
    assert again.answer is first.answer
    assert [r["pods"]["ready"] for r in group_nodes(again, "z/p")[:3]] == [0, 2, 0]
    source.map.close()
