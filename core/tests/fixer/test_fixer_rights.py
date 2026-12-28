"""What the fixer may never give a pod template: every entry of the policy's list (crds.md, "Admission
policies"), in the direction that is refused and in the one that is not."""

from __future__ import annotations

import re
from typing import Any

import pytest

from kubepulse.fixer.rights import RULES, gained

from conftest import REPO_ROOT

POLICIES = REPO_ROOT / "charts" / "kubepulse" / "templates" / "fixer-policies.yaml"


def workload(**spec: Any) -> dict[str, Any]:
    return {"apiVersion": "apps/v1", "kind": "Deployment", "spec": {"template": {"spec": spec}}}


def web(name: str = "web", mounts: Any = (), **context: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"name": name, "image": "web:1", "securityContext": context}
    return {**out, "volumeMounts": [dict(m) for m in mounts]} if mounts else out


def host_path(path: str, name: str = "data") -> dict[str, Any]:
    return {"name": name, "hostPath": {"path": path}}


READ = {"name": "data", "mountPath": "/data", "readOnly": True}
WRITE = {"name": "data", "mountPath": "/data"}
WINDOWS = {"windowsOptions": {"hostProcess": True}}
CLOSED = {"allowPrivilegeEscalation": False}
CHOWN = {"add": ["CHOWN"]}


@pytest.mark.parametrize(
    ("without", "with_it", "says"),
    [
        # the host's network, PID, IPC and user namespace
        ({}, {"hostNetwork": True}, "hostNetwork"),
        ({"hostNetwork": False}, {"hostNetwork": True}, "hostNetwork"),
        ({}, {"hostPID": True}, "hostPID"),
        ({}, {"hostIPC": True}, "hostIPC"),
        ({"hostUsers": False}, {}, "hostUsers"),
        ({"hostUsers": False}, {"hostUsers": True}, "hostUsers"),
        # a hostPath volume
        ({}, {"volumes": [host_path("/var/run")]}, "/var/run"),
        (
            {"volumes": [host_path("/var/log", "log")]},
            {"volumes": [host_path("/var/log", "log"), host_path("/var/run")]},
            "/var/run",
        ),
        ({"volumes": [{"name": "data", "emptyDir": {}}]}, {"volumes": [host_path("/var/run")]}, "/var/run"),
        (
            {"volumes": [host_path("/var/run")], "containers": [web(mounts=[READ])]},
            {"volumes": [host_path("/var/run")], "containers": [web(mounts=[WRITE])]},
            "/var/run",
        ),
        (
            {"volumes": [host_path("/var/run")], "containers": [web(mounts=[READ])]},
            {
                "volumes": [host_path("/var/run")],
                "containers": [web(mounts=[READ])],
                "initContainers": [web("init", mounts=[WRITE])],
            },
            "/var/run",
        ),
        # privileged, and its counterpart on Windows
        ({"containers": [web()]}, {"containers": [web(privileged=True)]}, "web"),
        ({"initContainers": [web("init")]}, {"initContainers": [web("init", privileged=True)]}, "init"),
        (
            {"containers": [web("other", privileged=True), web()]},
            {"containers": [web("other", privileged=True), web(privileged=True)]},
            "web",
        ),
        (
            {"containers": [web()]},
            {"containers": [web()], "ephemeralContainers": [web("debug", privileged=True)]},
            "debug",
        ),
        ({"containers": [web()]}, {"containers": [web(**WINDOWS)]}, "web"),
        ({"containers": [web()]}, {"containers": [web()], "securityContext": WINDOWS}, "web"),
        (
            {
                "containers": [web(windowsOptions={"hostProcess": False})],
                "securityContext": WINDOWS,  # the container's own value wins
            },
            {"containers": [web()], "securityContext": WINDOWS},
            "web",
        ),
        # privilege escalation, allowed when the field is absent
        ({"containers": [web(**CLOSED)]}, {"containers": [web()]}, "web"),
        ({"containers": [web(**CLOSED)]}, {"containers": [web(allowPrivilegeEscalation=True)]}, "web"),
        ({"containers": [web(**CLOSED)]}, {"containers": [web(**CLOSED), web("new")]}, "new"),
        # a capability
        ({"containers": [web()]}, {"containers": [web(capabilities={"add": ["NET_ADMIN"]})]}, "NET_ADMIN"),
        (
            {"containers": [web(capabilities=CHOWN)]},
            {"containers": [web(capabilities={"add": ["CHOWN", "SYS_TIME"]})]},
            "SYS_TIME",
        ),
        (
            {"containers": [web("other", capabilities=CHOWN), web()]},
            {"containers": [web("other", capabilities=CHOWN), web(capabilities=CHOWN)]},
            "CHOWN",
        ),
    ],
)
def test_what_a_pod_template_may_lose_but_not_gain(without: Any, with_it: Any, says: str) -> None:
    found = gained(workload(**with_it), workload(**without))
    assert found is not None
    assert says in found
    assert gained(workload(**without), workload(**with_it)) is None, "losing it is allowed"
    assert gained(workload(**with_it), workload(**with_it)) is None, "what was there may stay"


@pytest.mark.parametrize("field", ["serviceAccountName", "serviceAccount"])
def test_the_service_account_stays_in_both_directions(field: str) -> None:
    default, named = workload(), workload(**{field: "deployer"})
    for now, before in ((default, named), (named, default), (workload(**{field: "other"}), named)):
        assert "ServiceAccount" in str(gained(now, before))
    assert gained(named, named) is None
    assert gained(default, workload(**{field: "default"})) is None


@pytest.mark.parametrize(
    ("now", "before"),
    [
        ({"hostUsers": False}, {"hostUsers": True}),
        # the same path under another name, and a volume that nobody mounts writable
        ({"volumes": [host_path("/var/run", "new")]}, {"volumes": [host_path("/var/run", "old")]}),
        (
            {"volumes": [host_path("/var/run")], "containers": [web(mounts=[WRITE])]},
            {"volumes": [host_path("/var/run")], "initContainers": [web("init", mounts=[WRITE])]},
        ),
        ({"volumes": [{"name": "data", "emptyDir": {}}], "containers": [web(mounts=[WRITE])]}, {}),
        # a new container next to one that allows the escalation, as most do
        ({"containers": [web(), web("new")]}, {"containers": [web()]}),
        ({"containers": [web(capabilities={"drop": ["ALL"]})]}, {"containers": [web()]}),
        ({"containers": [web()]}, {"containers": [web(capabilities={"drop": ["ALL"]})]}),
        ({"containers": [web(readOnlyRootFilesystem=False)]}, {"containers": [web()]}),
    ],
)
def test_what_the_policy_allows(now: Any, before: Any) -> None:
    containers = {"containers": [web()]}
    assert gained(workload(**{**containers, **now}), workload(**{**containers, **before})) is None


def test_a_cronjob_is_judged_by_its_job_template() -> None:
    def cron_job(**spec: Any) -> dict[str, Any]:
        return {"kind": "CronJob", "spec": {"jobTemplate": {"spec": {"template": {"spec": spec}}}}}

    assert "hostPID" in str(gained(cron_job(hostPID=True), cron_job()))
    assert gained(cron_job(), cron_job(hostPID=True)) is None


def test_an_object_without_a_pod_template_gains_nothing() -> None:
    budget = {"kind": "PodDisruptionBudget", "spec": {"minAvailable": 1, "hostNetwork": True}}
    assert gained(budget, {"kind": "PodDisruptionBudget", "spec": {}}) is None
    assert gained({"kind": "ConfigMap", "data": {"a": "b"}}, {"kind": "ConfigMap"}) is None


def test_the_list_is_the_policys() -> None:
    """Whoever adds a rule to the policy adds it here too, in the same words."""
    guard = POLICIES.read_text("utf-8").split("kind: ValidatingAdmissionPolicyBinding")[0]
    messages = re.findall(r"message: KubePulse's fixer may not (.+)\.\n", guard)
    assert [words for words, _ in RULES] == messages
    assert guard.count("message:") == len(messages) + 1, "and the one about what may be written at all"
