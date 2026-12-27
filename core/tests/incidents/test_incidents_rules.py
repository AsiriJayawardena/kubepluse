"""The cause-rule table (data-formats §9), one test per row, from recorded-style objects.

Each case builds the observations core would make (pods, nodes and Events through the library's own
parsers and intake functions), collects them as an entity's signals, and checks which row matches.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta

import pytest

from incidentfixtures import (
    BACKOFF_PULL,
    NOT_FOUND,
    NOT_READY_UNKNOWN,
    TAINT_MESSAGE,
    at,
    event,
    events,
    node,
    node_state,
    pod,
    ts,
)
from kubepulse.incidents import RULES, classify, event_from_object, pod_from_object, resolve_workload
from kubepulse.incidents.links import (
    TRIGGER_SKEW,
    ChangeView,
    matches_kind,
    narrows_scheduling,
    trigger_cutoff,
    view,
)
from kubepulse.incidents.rules import (
    EVENT_RULES,
    FAMILIES,
    RULES_BY_ID,
    SignalFacts,
    describe,
    event_signal,
)
from kubepulse.incidents.signals import (
    EventRecord,
    Observation,
    PodState,
    detection_from_dict,
    detection_observation,
    event_observation,
    node_observations,
    pod_observations,
    referenced_configmaps,
    workload_from_object,
)

NOW = at(300)
OPEN_AFTER = timedelta(seconds=120)


def seen(observations: Sequence[Observation]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for o in observations:
        out.setdefault(o.signal, []).append(o.message)
    return out


def from_pod(**kwargs: object) -> list[Observation]:
    return pod_observations(pod_from_object(pod("web-6c8d9f7b5-aaaaa", **kwargs)), NOW, open_after=OPEN_AFTER)  # type: ignore[arg-type]


def from_event(reason: str, note: str) -> list[Observation]:
    (record,) = events(event(reason, note, name="web-6c8d9f7b5-aaaaa", first=ts(200), last=ts(290)))
    signal = event_signal(record.reason, record.message)
    assert signal is not None
    observation = event_observation(record, signal, NOW, hold=OPEN_AFTER)
    assert observation is not None
    return [observation]


def from_node(raw: dict[str, object], agent: str) -> list[Observation]:
    return node_observations(node_state(raw, agent=agent, agent_since=ts(10) if agent == "silent" else None))


def from_detection(features: list[tuple[str, float]], *, signal: str = "Detection") -> list[Observation]:
    det = detection_from_dict(
        {
            "id": "d_1",
            "ts": ts(240),
            "detector": "holt-winters",
            "mode": "baseline",
            "entity_kind": "node",
            "entity": "worker-1",
            "risk": 0.7,
            "contributing_signals": [
                {"feature": f, "entity": "worker-1", "delta": d, "weight": 1.0} for f, d in features
            ],
            "explanation": "",
        }
    )
    observation = detection_observation(det, NOW, threshold=0.6, active=timedelta(seconds=120), signal=signal)
    assert observation is not None
    return [observation]


UNAUTHORIZED = (
    "failed to authorize: failed to fetch anonymous token: "
    "unexpected status from GET request: 401 Unauthorized"
)
NO_SUCH_HOST = "dial tcp: lookup registry.example.internal on 10.96.0.10:53: no such host"
UNREAD_MESSAGE = "failed to sync configmap cache: timed out waiting for the condition"

CASES: list[tuple[str, list[Observation], str | None]] = [
    (
        "image_pull.not_found",
        from_pod(phase="Pending", ready=False, waiting=("ErrImagePull", NOT_FOUND)),
        None,
    ),
    (
        "image_pull.not_found",
        # ImagePullBackOff's own message names no cause; the kubelet's pull event does.
        from_pod(phase="Pending", ready=False, waiting=("ImagePullBackOff", BACKOFF_PULL))
        + from_event("Failed", f'Failed to pull image "x": {NOT_FOUND}'),
        None,
    ),
    ("image_pull.auth", from_pod(phase="Pending", ready=False, waiting=("ErrImagePull", UNAUTHORIZED)), None),
    (
        "image_pull.unreachable",
        from_pod(phase="Pending", ready=False, waiting=("ErrImagePull", NO_SUCH_HOST)),
        None,
    ),
    (
        "image_pull.invalid_name",
        from_pod(
            phase="Pending", ready=False, waiting=("InvalidImageName", 'couldn\'t parse image name "Web:V2"')
        ),
        None,
    ),
    (
        "image_pull.other",
        from_pod(phase="Pending", ready=False, waiting=("ImagePullBackOff", BACKOFF_PULL)),
        None,
    ),
    (
        "oom",
        from_pod(
            ready=False,
            running=False,
            waiting=("CrashLoopBackOff", "back-off 20s restarting failed container"),
            last=("OOMKilled", 137, ts(290)),
        ),
        None,
    ),
    (
        "crash_loop",
        from_pod(
            ready=False,
            running=False,
            waiting=("CrashLoopBackOff", "back-off 20s restarting failed container"),
            last=("Error", 1, ts(290)),
        ),
        None,
    ),
    (
        "config_error",
        from_pod(
            phase="Pending",
            ready=False,
            waiting=("CreateContainerConfigError", 'configmap "app-config" not found'),
        ),
        None,
    ),
    (
        "config_error.unread",
        from_pod(phase="Pending", ready=False, waiting=("CreateContainerConfigError", UNREAD_MESSAGE)),
        None,
    ),
    ("config_error.unread", from_event("Failed", f"Error: {UNREAD_MESSAGE}"), None),
    (
        "unschedulable",
        from_pod(node=None, phase="Pending", ready=False, unschedulable=(TAINT_MESSAGE, ts(100))),
        None,
    ),
    ("unschedulable", from_event("FailedScheduling", TAINT_MESSAGE), None),
    (
        "probe_failure",
        from_event("Unhealthy", "Readiness probe failed: HTTP probe failed with statuscode: 503"),
        None,
    ),
    ("probe_failure", from_pod(ready=False), None),
    (
        "node_down.unreachable",
        from_node(node(ready="Unknown", since=ts(45), **NOT_READY_UNKNOWN), "silent"),  # type: ignore[arg-type]
        "silent",
    ),
    (
        "node_down.kubelet",
        from_node(node(ready="Unknown", since=ts(45), **NOT_READY_UNKNOWN), "reporting"),  # type: ignore[arg-type]
        "reporting",
    ),
    (
        "node_down.not_ready",
        from_node(
            node(
                ready="False",
                since=ts(45),
                reason="KubeletNotReady",
                message="container runtime network not ready: NetworkReady=false",
            ),
            "reporting",
        ),
        "reporting",
    ),
    (
        "node_down.no_agent",
        from_node(node(ready="Unknown", since=ts(45), **NOT_READY_UNKNOWN), "missing"),  # type: ignore[arg-type]
        "missing",
    ),
    (  # core cannot read the agent Leases (data-formats §9 "Core"): no agent signal, no agent claim
        "node_down.no_agent",
        from_node(node(ready="False", since=ts(45), reason="KubeletNotReady"), "unknown"),
        "unknown",
    ),
    ("node_pressure", from_node(node(pressure="MemoryPressure", since=ts(45)), "reporting"), "reporting"),
    (
        "network",
        [Observation(kind="rule", signal="NetworkProbeDrop", subject="cluster", ref="network:cluster")],
        None,
    ),
    ("agent_problem", from_node(node(), "silent"), "silent"),
    ("agent_problem", from_detection([("agent_silent", 1.0)], signal="AgentOnlyDetection"), None),
    ("unknown", from_detection([("cpu_saturation", 0.4)]), None),
]


@pytest.mark.parametrize(
    ("expected", "observations", "agent"), CASES, ids=[f"{c[0]}-{i}" for i, c in enumerate(CASES)]
)
def test_each_row(expected: str, observations: list[Observation], agent: str | None) -> None:
    assert observations, "the recorded objects must give signals"
    rule = classify(seen(observations), agent=agent)
    assert rule is not None
    assert rule.id == expected


def test_every_row_has_a_case_and_the_order_is_the_spec_order() -> None:
    assert [r.id for r in RULES] == [
        "image_pull.not_found",
        "image_pull.auth",
        "image_pull.unreachable",
        "image_pull.invalid_name",
        "image_pull.other",
        "oom",
        "crash_loop",
        "config_error",
        "config_error.unread",
        "unschedulable",
        "probe_failure",
        "node_down.unreachable",
        "node_down.kubelet",
        "node_down.not_ready",
        "node_down.no_agent",
        "node_pressure",
        "network",
        "agent_problem",
        "unknown",
    ]
    assert {c[0] for c in CASES} == set(RULES_BY_ID)
    for rule in RULES:
        assert rule.signals <= set(FAMILIES), rule.id
        if rule.type is not None:
            assert 0 < rule.confidence <= rule.confidence_with_change <= 1


def test_earlier_rows_win_and_the_agent_row_only_matches_alone() -> None:
    crash = seen(
        from_pod(
            ready=False, running=False, waiting=("CrashLoopBackOff", "back-off"), last=("Error", 1, ts(290))
        )
        + from_pod(ready=False)
    )
    rule = classify(crash)
    assert rule is not None
    assert rule.id == "crash_loop"  # not probe_failure
    mixed = {"AgentSilentReady": [""], "Detection": [""]}
    rule = classify(mixed)
    assert rule is not None
    assert rule.id == "unknown"
    assert classify({}) is None


def test_messages_match_case_insensitively() -> None:
    rule = classify({"ErrImagePull": ["... MANIFEST UNKNOWN ..."]})
    assert rule is not None
    assert rule.id == "image_pull.not_found"


def test_an_object_that_could_not_be_read_in_time_is_not_called_missing() -> None:
    # Recorded in the clean E2 trial dev-s1-control-1 (2026-12-26): the API server restarted.
    signal = "CreateContainerConfigError"
    missing = 'configmap "app-config" not found'
    for messages, expected in (
        ([UNREAD_MESSAGE], "config_error.unread"),
        ([UNREAD_MESSAGE.replace("configmap", "secret").upper()], "config_error.unread"),
        ([missing], "config_error"),
        ([UNREAD_MESSAGE, missing], "config_error"),  # one of the two is really missing
        ([], "config_error"),
    ):
        rule = classify({signal: messages})
        assert rule is not None
        assert rule.id == expected, messages
    facts = SignalFacts(messages=[UNREAD_MESSAGE, missing])
    assert describe(RULES_BY_ID["config_error"], {signal: facts}) == (
        f"A referenced ConfigMap or Secret (or a key in it) is missing: {missing}"
    )
    assert describe(RULES_BY_ID["config_error.unread"], {signal: SignalFacts(messages=[UNREAD_MESSAGE])}) == (
        "The node could not read a referenced ConfigMap or Secret from the API server in time: "
        f"{UNREAD_MESSAGE}"
    )


# ---------------------------------------------------------------- Event reasons


@pytest.mark.parametrize(
    ("reason", "message", "signal"),
    [
        ("FailedScheduling", TAINT_MESSAGE, "Unschedulable"),
        (
            "Unhealthy",
            "Liveness probe failed: Get http://10.244.1.7:8080/healthz: connection refused",
            "Unhealthy",
        ),
        ("Failed", 'Failed to pull image "x:v2": rpc error: not found', "ErrImagePull"),
        ("Failed", "Error: ErrImagePull", "ErrImagePull"),
        ("Failed", "Error: ImagePullBackOff", "ImagePullBackOff"),
        ("BackOff", 'Back-off pulling image "x:v2"', "ImagePullBackOff"),
        ("Failed", "Error: ErrImageNeverPull", "ErrImageNeverPull"),
        ("Failed", "Error: InvalidImageName", "InvalidImageName"),
        (
            "InspectFailed",
            'Failed to apply default image tag "Web:V2": couldn\'t parse image reference',
            "InvalidImageName",
        ),
        ("BackOff", "Back-off restarting failed container web in pod web-1_s14(uid)", "CrashLoopBackOff"),
        ("Failed", 'Error: configmap "app-config" not found', "CreateContainerConfigError"),
        (
            "Failed",
            "Error: couldn't find key LOG_LEVEL in ConfigMap s14/app-config",
            "CreateContainerConfigError",
        ),
        ("Failed", 'Error: secret "db" not found', "CreateContainerConfigError"),
        ("Failed", "Error: context deadline exceeded", None),
        ("Killing", "Stopping container web", None),
        ("NodeNotReady", "Node worker-2 status is now: NodeNotReady", None),
    ],
)
def test_event_reasons(reason: str, message: str, signal: str | None) -> None:
    assert event_signal(reason, message) == signal


def test_event_rules_name_known_signals() -> None:
    assert {r.signal for r in EVENT_RULES} <= set(FAMILIES)


# ---------------------------------------------------------------- parsers


def test_pod_parser_reads_owner_status_and_references() -> None:
    raw = pod(
        "web-6c8d9f7b5-aaaaa",
        ready=False,
        running=False,
        waiting=("CrashLoopBackOff", "back-off"),
        last=("Error", 1, ts(10)),
        restarts=4,
        configmap_name="app-config",
    )
    state = pod_from_object(raw)
    assert state.key == "/Pod/s14/web-6c8d9f7b5-aaaaa"
    assert state.workload == "apps/Deployment/s14/s14-web"  # from the pod-template-hash suffix
    assert state.node == "worker-1"
    assert state.ready is False
    (container,) = state.containers
    assert (
        container.waiting_reason,
        container.last_reason,
        container.last_exit_code,
        container.restart_count,
    ) == (
        "CrashLoopBackOff",
        "Error",
        1,
        4,
    )
    assert referenced_configmaps(raw) == ("/ConfigMap/s14/app-config", "/ConfigMap/s14/app-config-env")


def test_owner_chain_through_the_cache() -> None:
    job_pod = pod("backup-28912345-abcde", owner="backup-28912345", owner_kind="Job")
    cache = {
        "batch/Job/s14/backup-28912345": {
            "metadata": {
                "ownerReferences": [
                    {"apiVersion": "batch/v1", "kind": "CronJob", "name": "backup", "controller": True}
                ]
            }
        }
    }
    assert resolve_workload(job_pod, cache.get) == "batch/CronJob/s14/backup"
    assert resolve_workload(job_pod) == "batch/Job/s14/backup-28912345"
    bare = pod("debug")
    bare["metadata"].pop("ownerReferences")
    assert resolve_workload(bare) == "/Pod/s14/debug"
    rs_pod = pod("web-6c8d9f7b5-aaaaa")
    replicaset = {
        "metadata": {
            "ownerReferences": [
                {"apiVersion": "apps/v1", "kind": "Deployment", "name": "s14-web", "controller": True}
            ]
        }
    }
    assert resolve_workload(rs_pod, {"apps/ReplicaSet/s14/s14-web-6c8d9f7b5": replicaset}.get) == DEPLOY_KEY


DEPLOY_KEY = "apps/Deployment/s14/s14-web"


def test_event_parser_reads_every_form() -> None:
    modern = event_from_object(
        event("BackOff", BACKOFF_PULL, name="p", first=ts(1), last=ts(9), count=4, uid="u1")
    )
    assert modern is not None
    assert (modern.regarding, modern.first_seen, modern.last_seen, modern.count, modern.id) == (
        "/Pod/s14/p",
        ts(1),
        ts(9),
        4,
        "u1",
    )
    core_v1 = event_from_object(
        {
            "apiVersion": "v1",
            "kind": "Event",
            "metadata": {"uid": "u2"},
            "involvedObject": {"kind": "Node", "name": "worker-2", "apiVersion": "v1"},
            "reason": "NodeNotReady",
            "message": "Node worker-2 status is now: NodeNotReady",
            "firstTimestamp": ts(5),
            "lastTimestamp": ts(6),
            "count": 2,
            "source": {"component": "node-controller"},
        }
    )
    assert core_v1 is not None
    assert (core_v1.regarding, core_v1.reporting_controller, core_v1.count) == (
        "/Node//worker-2",
        "node-controller",
        2,
    )
    row = event_from_object(
        {
            "id": "e_1",
            "ts": ts(7),
            "type": "Warning",
            "reason": "Unhealthy",
            "regarding": "/Pod/s14/p",
            "note": "x",
        }
    )
    assert row is not None
    assert (row.ref, row.regarding, row.last_seen, row.message) == ("e_1", "/Pod/s14/p", ts(7), "x")
    assert event_from_object({"reason": "X"}) is None


def test_workload_availability() -> None:
    deployment = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": {"name": "web", "namespace": "s14"},
        "spec": {"replicas": 3},
        "status": {"availableReplicas": 1},
    }
    state = workload_from_object(deployment)
    assert state is not None
    assert (state.key, state.desired, state.available) == ("apps/Deployment/s14/web", 3, 1)
    daemonset = {
        "apiVersion": "apps/v1",
        "kind": "DaemonSet",
        "metadata": {"name": "kube-proxy", "namespace": "kube-system"},
        "status": {"desiredNumberScheduled": 4, "numberAvailable": 4},
    }
    state = workload_from_object(daemonset)
    assert state is not None
    assert (state.desired, state.available) == (4, 4)
    assert workload_from_object({"apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": "j"}}) is None


def test_oom_without_a_restart_since_is_not_a_signal() -> None:
    """A single OOM kill followed by a healthy restart is not a held signal."""
    old_oom = from_pod(last=("OOMKilled", 137, ts(0)))  # ready, OOM 300 s ago
    assert [o.signal for o in old_oom] == []
    recent = from_pod(last=("OOMKilled", 137, ts(250)))  # ready, OOM 50 s ago
    assert [o.signal for o in recent] == ["OOMKilled"]


# ---------------------------------------------------------------- Events about pods (§9)

READINESS = "Readiness probe failed: HTTP probe failed with statuscode: 503"
POD_NAME = "web-6c8d9f7b5-aaaaa"


def unhealthy(*, first: float = 200, last: float = 290, object_uid: str | None = None) -> EventRecord:
    (record,) = events(
        event("Unhealthy", READINESS, name=POD_NAME, first=ts(first), last=ts(last), object_uid=object_uid)
    )
    return record


def pod_state(**kwargs: object) -> PodState:
    return pod_from_object(pod(POD_NAME, **kwargs))  # type: ignore[arg-type]


def test_the_parsers_read_the_uids_that_tell_a_recreated_pod_apart() -> None:
    state = pod_state(uid="uid-new", created=ts(100))
    assert (state.uid, state.created) == ("uid-new", ts(100))
    assert unhealthy(object_uid="uid-old").regarding_uid == "uid-old"
    row = event_from_object(
        {"id": "e_1", "ts": ts(7), "reason": "Unhealthy", "regarding": "/Pod/s14/p", "regarding_uid": "u"}
    )
    assert row is not None
    assert row.regarding_uid == "u"
    assert unhealthy().regarding_uid is None


@pytest.mark.parametrize(
    ("record", "state", "active"),
    [
        # The same pod (uids match), or no uid on either side and an occurrence since its creation.
        (unhealthy(object_uid="uid-1"), {"uid": "uid-1", "ready": False}, True),
        (unhealthy(), {"created": ts(250), "ready": False}, True),
        # A StatefulSet pod re-created under its name: its predecessor's Events are not about it.
        (unhealthy(object_uid="uid-old"), {"uid": "uid-new", "ready": False}, False),
        (unhealthy(last=240), {"created": ts(250), "ready": False}, False),
        # Ready again since the latest failure: the condition the Event describes is over.
        (unhealthy(), {"ready": True, "ready_since": ts(295)}, False),
        (unhealthy(), {"ready": True, "ready_since": ts(290)}, False),
        # Ready all along: a failure below the probe's failureThreshold keeps its full hold.
        (unhealthy(), {"ready": True, "ready_since": ts(-600)}, True),
        # A pod that is not scheduled runs no probes: the Event is about an earlier pod of its name.
        (unhealthy(), {"node": None, "phase": "Pending", "ready": False}, False),
    ],
    ids=[
        "same-uid",
        "no-uid-since-creation",
        "recreated-uid",
        "no-uid-before-creation",
        "ready-again",
        "ready-again-same-second",
        "ready-throughout",
        "unscheduled",
    ],
)
def test_an_unhealthy_event_counts_for_its_own_pod_until_it_is_ready_again(
    record: EventRecord, state: dict[str, object], active: bool
) -> None:
    observation = event_observation(record, "Unhealthy", NOW, hold=OPEN_AFTER, pod=pod_state(**state))
    assert (observation is not None) == active


def test_failed_scheduling_ends_when_the_pod_is_scheduled() -> None:
    (record,) = events(
        event(
            "FailedScheduling",
            TAINT_MESSAGE,
            name=POD_NAME,
            first=ts(200),
            last=ts(290),
            controller="default-scheduler",
        )
    )
    pending = pod_state(node=None, phase="Pending", ready=False, unschedulable=(TAINT_MESSAGE, ts(200)))
    scheduled = pod_state(ready=False)
    assert event_observation(record, "Unschedulable", NOW, hold=OPEN_AFTER, pod=pending) is not None
    assert event_observation(record, "Unschedulable", NOW, hold=OPEN_AFTER, pod=scheduled) is None
    # Other Events keep the full hold whatever the pod shows.
    (backoff,) = events(event("BackOff", BACKOFF_PULL, name=POD_NAME, first=ts(200), last=ts(290)))
    assert event_observation(backoff, "ImagePullBackOff", NOW, hold=OPEN_AFTER, pod=pod_state()) is not None


@pytest.mark.parametrize(
    ("first", "last", "created", "since"),
    [
        (250, 290, None, 250),  # the episode began within the window: every occurrence is in it
        (-3 * 86400, 290, None, 290),  # a row grown for days: only its latest occurrence is known here
        (150, 290, None, 290),  # began just before the window
        (250, 290, 270, 270),  # never before the pod existed
    ],
)
def test_an_event_signal_starts_at_an_occurrence_inside_the_window(
    first: float, last: float, created: float | None, since: float
) -> None:
    record = unhealthy(first=first, last=last)
    state = pod_state(ready=False, created=ts(created) if created is not None else None)
    observation = event_observation(record, "Unhealthy", NOW, hold=OPEN_AFTER, pod=state)
    assert observation is not None
    assert observation.since == at(since)


def test_the_event_hold_is_strict() -> None:
    """One occurrence never holds a signal for a whole openAfterSeconds, so it can never open alone."""
    record = unhealthy(first=180, last=180)
    assert event_observation(record, "Unhealthy", at(299), hold=OPEN_AFTER) is not None
    assert event_observation(record, "Unhealthy", at(300), hold=OPEN_AFTER) is None


# ---------------------------------------------------------------- likely trigger direction (§9)


def node_change(
    summary: tuple[str, ...], *, op: str = "update", fields: tuple[str, ...] = ("spec.taints",)
) -> ChangeView:
    found = view(
        {
            "id": "c_1",
            "ts": ts(0),
            "object": "/Node//worker-2",
            "op": op,
            "category": "node",
            "fields": list(fields) if op == "update" else [],
            "summary": list(summary),
            "manager": "kubectl",
        }
    )
    assert found is not None
    return found


@pytest.mark.parametrize(
    ("summary", "op", "fields", "narrows"),
    [
        (("cordoned",), "update", ("spec.unschedulable",), True),
        (("uncordoned",), "update", ("spec.unschedulable",), False),
        (("taint +dedicated=gpu:NoSchedule",), "update", ("spec.taints",), True),
        (("taint -dedicated=gpu:NoSchedule",), "update", ("spec.taints",), False),
        (
            ("taint +dedicated=gpu:NoExecute", "taint -dedicated=gpu:PreferNoSchedule"),
            "update",
            ("spec.taints",),
            True,
        ),
        (("taint +node.kubernetes.io/unschedulable:NoSchedule",), "update", ("spec.taints",), False),
        (("taint -node.kubernetes.io/unschedulable:NoSchedule",), "update", ("spec.taints",), False),
        (("label disk removed",), "update", ("metadata.labels[disk]",), True),
        (("label zone: a → b",), "update", ("metadata.labels[zone]",), True),
        (("label zone=b added",), "update", ("metadata.labels[zone]",), False),
        (("deleted",), "delete", (), True),
        (("created",), "create", (), False),
        (("kubelet v1.30.4 → v1.31.0",), "update", ("status.nodeInfo.kubeletVersion",), False),
    ],
)
def test_a_node_record_is_an_unschedulable_trigger_only_when_it_narrows_where_pods_fit(
    summary: tuple[str, ...], op: str, fields: tuple[str, ...], narrows: bool
) -> None:
    change = node_change(summary, op=op, fields=fields)
    assert narrows_scheduling(change) is narrows
    assert matches_kind("scheduling", change, entity_key="apps/Deployment/shop/api") is narrows


def test_the_trigger_cutoff_is_the_first_signal_start_plus_the_skew_and_never_after_opening() -> None:
    assert trigger_cutoff(at(300), []) == at(300)
    assert trigger_cutoff(at(300), [at(40), at(20)]) == at(20) + TRIGGER_SKEW
    assert trigger_cutoff(at(300), [at(295)]) == at(300)
    assert TRIGGER_SKEW.total_seconds() == 10
