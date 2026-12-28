"""The process around the loop: start-up, the Lease, the probes, a clean stop, and light imports."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from typing import Any

import pytest

from fixerfake import NAMESPACE, Bench, Call
from kubepulse import cli
from kubepulse.fixer import loop, run
from kubepulse.fixer.health import CONTACT_S, LOOP_S, STEP_S, Health, serve
from kubepulse.fixer.metrics import FixerMetrics
from kubepulse.fixer.run import LEASE, FixerProcess

# ---------------------------------------------------------------- start-up


@pytest.mark.parametrize(
    ("flags", "says"),
    [
        ([], "nothing is allowed"),
        (["--allow-namespace", "kube-system"], "kube-system is a system namespace"),
        (["--allow-namespace", "kubepulse-system"], "one of KubePulse's own namespaces"),
        (["--allow-namespace", "my-own"], "one of KubePulse's own namespaces"),
        (["--allow-object", "v1/Secret/shop/token"], "Secrets are never read or changed"),
        (["--allow-object", "v1/Node//n1"], "Nodes are never changed"),
        (["--allow-object", "rbac.authorization.k8s.io/v1/ClusterRole//admin"], "RBAC objects are never"),
        (["--allow-object", "coredns"], "does not name an object"),
        (["--allow-namespace", "shop", "--max-per-hour", "0"], "must be 1 to 20"),
        (["--allow-namespace", "shop"], "the fixer runs only in a pod"),
    ],
)
def test_the_fixer_refuses_to_start(
    flags: list[str], says: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("POD_NAMESPACE", "my-own")
    monkeypatch.delenv("KUBERNETES_SERVICE_HOST", raising=False)
    assert cli.main(["fixer", *flags]) == 2
    assert says in capsys.readouterr().err


def test_the_namespace_must_be_known(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("POD_NAMESPACE", raising=False)
    assert cli.main(["fixer", "--allow-namespace", "shop"]) == 2
    assert "give --namespace, or set POD_NAMESPACE" in capsys.readouterr().err


def test_the_flags_reach_the_process(monkeypatch: pytest.MonkeyPatch) -> None:
    started: list[Any] = []
    monkeypatch.setattr(run, "run", lambda *args, **options: started.append((args, options)))
    flags = ["--allow-namespace", "shop", "--allow-namespace", "web", "--namespace", "kp", "--port", "9000"]
    peer = "crd.projectcalico.org/v1/BGPPeer//mine"
    assert cli.main(["fixer", *flags, "--allow-object", peer, "--max-per-hour", "2"]) == 0
    (((namespace, allowed), options),) = started
    assert (namespace, options) == ("kp", {"port": 9000, "log_level": "info"})
    assert (allowed.namespaces, allowed.max_per_hour) == ({"shop", "web"}, 2)
    assert [str(ref) for ref in allowed.objects] == [peer]


def test_the_imports_stay_light() -> None:
    """No database, web framework, model client or cluster library before it is needed."""
    heavy = ("sqlalchemy", "fastapi", "uvicorn", "httpx", "pandas", "numpy", "torch", "kubernetes")
    code = f"import sys, kubepulse.fixer.run; print([m for m in {heavy} if m in sys.modules])"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)  # noqa: S603
    assert out.stdout.strip() == "[]"


# ---------------------------------------------------------------- the Lease


@pytest.fixture(autouse=True)
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ACTIVE_S", "IDLE_S"):
        monkeypatch.setattr(loop, name, 0.01)
        if hasattr(run, name):
            monkeypatch.setattr(run, name, 0.01)


class Cluster(Bench):
    """The bench with the real clock and whole processes instead of single rounds."""

    def __post_init__(self) -> None:
        super().__post_init__()
        self.clock.wall = lambda: datetime.now(UTC)  # type: ignore[method-assign]
        self.stops: list[asyncio.Event] = []
        self.tasks: list[asyncio.Task[None]] = []

    def start(self, name: str) -> FixerProcess:
        process = FixerProcess(
            self.server,
            NAMESPACE,
            self.fixer._allowed,
            name,
            retry_period=0.02,
            lease_duration=1.0,
            renew_deadline=0.6,
        )
        stop = asyncio.Event()
        self.stops.append(stop)
        self.tasks.append(asyncio.create_task(process.run(stop)))
        return process

    async def stop(self, number: int = 0) -> None:
        self.stops[number].set()
        await asyncio.wait_for(self.tasks[number], 10)

    def holder(self) -> str | None:
        lease = self.server.get_object("coordination.k8s.io", "leases", LEASE, NAMESPACE)
        return None if lease is None else lease["spec"]["holderIdentity"]


async def until(condition: Callable[[], object], seconds: float = 10) -> None:
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "it did not happen in time"
        await asyncio.sleep(0.01)


def in_a_loop(scenario: Callable[[], Coroutine[Any, Any, None]]) -> None:
    asyncio.run(scenario())


def test_one_pod_leads_and_the_other_waits() -> None:
    async def scenario() -> None:
        cluster = Cluster().plan()
        assert isinstance(cluster, Cluster)
        first = cluster.start("pod-a")
        await until(lambda: cluster.phase() == "Checked")
        second = cluster.start("pod-b")
        await until(lambda: second.health.not_ready() == "")
        assert (cluster.holder(), first.health.leads, second.health.leads) == ("pod-a", True, False)

        cluster.approve()
        await until(lambda: cluster.phase() == "Verifying")
        assert len(cluster.writes()) == 1

        # The first pod gives the Lease back when it stops, and the second one goes on.
        await cluster.stop(0)
        await until(lambda: cluster.holder() == "pod-b")
        cluster.judge("does_not_work")
        await until(lambda: cluster.phase() == "Done")
        assert (cluster.image(), len(cluster.writes())) == ("web:2", 2)
        await cluster.stop(1)
        assert cluster.holder() is None

    in_a_loop(scenario)


def test_a_stop_during_the_write_still_stores_its_result() -> None:
    async def scenario() -> None:
        cluster = Cluster().plan()
        assert isinstance(cluster, Cluster)
        here = asyncio.get_running_loop()

        def stop_now(call: Call, when: str) -> None:
            if when == "before" and call.write:
                here.call_soon_threadsafe(cluster.stops[0].set)
                time.sleep(0.2)

        cluster.server.hooks.append(stop_now)
        cluster.start("pod-a")
        await until(lambda: cluster.phase() == "Checked")
        cluster.approve()
        await asyncio.wait_for(cluster.tasks[0], 10)
        assert (cluster.phase(), cluster.image(), cluster.holder()) == ("Verifying", "web:1", None)

    in_a_loop(scenario)


def test_a_pod_that_loses_the_lease_sends_nothing_more() -> None:
    """Its thread waits for an answer while another pod takes over, and then finds its term ended."""

    async def scenario() -> None:
        cluster = Cluster().plan()
        assert isinstance(cluster, Cluster)

        def somebody_else_takes_the_lease(call: Call, when: str) -> None:
            if when == "after" and call.status and "Applying" in str(call.body):
                lease = cluster.server.get_object("coordination.k8s.io", "leases", LEASE, NAMESPACE)
                assert lease is not None
                lease["spec"] |= {"holderIdentity": "pod-x", "leaseDurationSeconds": 3600}
                cluster.server.update(lease)
                time.sleep(0.3)

        cluster.server.hooks.append(somebody_else_takes_the_lease)
        process = cluster.start("pod-a")
        await until(lambda: cluster.phase() == "Checked")
        cluster.approve()
        await until(lambda: not process.health.leads)
        await asyncio.sleep(0.5)
        assert (cluster.phase(), cluster.writes(), cluster.holder()) == ("Applying", [], "pod-x")
        await cluster.stop()

    in_a_loop(scenario)


def test_a_pod_is_not_ready_before_the_policies_are_there() -> None:
    """Helm creates them after the Deployment."""

    async def scenario() -> None:
        cluster = Cluster().plan()
        assert isinstance(cluster, Cluster)
        there, cluster.server.guard = cluster.server.guard, None
        process = cluster.start("pod-a")
        await until(lambda: "kubepulse-fixer-guard" in process.health.not_ready())
        assert process.health.not_alive() == "", "a restart would not help"
        assert cluster.phase() != "Checked"
        cluster.server.guard = there
        await until(lambda: cluster.phase() == "Checked")
        await until(lambda: process.health.not_ready() == "")
        await cluster.stop()

    in_a_loop(scenario)


def test_the_loop_goes_on_after_a_failure_nobody_expected(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        cluster = Cluster().plan()
        assert isinstance(cluster, Cluster)
        fails = iter([True, True])
        real = loop.Fixer.round

        def round_(self: loop.Fixer) -> float:
            if next(fails, False):
                raise ValueError("a bug")
            return real(self)

        monkeypatch.setattr(loop.Fixer, "round", round_)
        cluster.start("pod-a")
        await until(lambda: cluster.phase() == "Checked")
        await cluster.stop()

    in_a_loop(scenario)


# ---------------------------------------------------------------- probes and metrics


def get(port: int, path: str) -> tuple[int, str]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as answer:
            return answer.status, answer.read().decode()
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode()


def test_the_probes() -> None:
    now = [0.0]
    health = Health(lambda: now[0])
    server = serve(health, FixerMetrics().text, 0)
    port = server.server_port
    try:
        assert get(port, "/healthz") == (200, "ok")
        assert get(port, "/readyz") == (503, "the API server does not answer"), "not yet"
        health.contact()
        assert get(port, "/readyz") == (200, "ok"), "a standby pod is ready"
        health.leads, health.lists = True, False
        assert get(port, "/readyz") == (503, "the RemediationFix objects cannot be listed")
        assert get(port, "/healthz") == (200, "ok"), "a restart would not help"
        health.lists, health.unguarded = True, "the policy did not refuse"
        assert get(port, "/readyz") == (503, "no change is made: the policy did not refuse")
        assert get(port, "/healthz") == (200, "ok")
        health.leads = False
        assert get(port, "/readyz") == (200, "ok"), "a standby pod has not asked"
        health.leads, health.unguarded = True, ""
        now[0] = CONTACT_S + 1
        assert LOOP_S <= CONTACT_S
        assert get(port, "/healthz") == (503, "the event loop is stuck")
        health.beat()
        assert get(port, "/healthz") == (200, "ok")
        assert get(port, "/readyz") == (503, "the API server does not answer")
        now[0] = STEP_S + 1
        health.beat()
        assert get(port, "/healthz") == (503, "a step does not end")
        health.leads = False
        assert get(port, "/healthz") == (200, "ok")
        assert get(port, "/nothing?x=1") == (404, "not found")
    finally:
        server.shutdown()
        server.server_close()


def test_the_metrics_are_the_fixers_own() -> None:
    bench = Bench().plan().run(6).approve().run(3)
    text = bench.metrics.text().decode()
    assert 'kubepulse_fixer_writes_total{kind="Deployment",result="applied"} 1.0' in text
    assert 'kubepulse_fixer_phase{phase="Verifying"} 1.0' in text
    assert 'kubepulse_fixer_phase{phase="Applying"} 0.0' in text
    assert 'kubepulse_fixer_undo_total{result="failed"} 0.0' in text
    assert "kubepulse_core" not in text, "a second pod with core's metrics would confuse core's dashboards"
    bench.judge("works").run(8)
    assert 'kubepulse_fixer_phase{phase="Verifying"} 0.0' in bench.metrics.text().decode()


def test_the_lease_document() -> None:
    """The Lease that core reads for `fixer.last_seen` (api.md "Fixes")."""

    async def scenario() -> None:
        cluster = Cluster()
        cluster.start("pod-a")
        await until(lambda: cluster.holder() == "pod-a")
        lease = cluster.server.get_object("coordination.k8s.io", "leases", "kubepulse-fixer", NAMESPACE)
        assert lease is not None
        assert "renewTime" in json.dumps(lease["spec"])
        await cluster.stop()

    in_a_loop(scenario)
