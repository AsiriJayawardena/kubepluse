"""Core and the fixer together, in one process, against one fake API server.

`CoreApi` is core's connection to `FixerServer`. It lets core do only what its Role allows (crds.md,
"RemediationFix"): create, change the `spec` of and delete a RemediationFix, and read the fixer's Lease.
It checks every object against the CRD's schema and its rules, so a request that a real API server would
refuse fails the test.

`Bench` has the store, one or more cores and the real fixer. Nothing runs by itself: `run` lets the time
pass and gives everybody a turn. A core sees the cluster as it was at the start of its turn, unless it is
`late`. The Deployment controller and the kubelet are played by the test (`deploy`).
"""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import fixerfake
from fixerfake import NAMESPACE, Call, FixerServer, Stopped
from fixfixtures import Answers, World, s14
from incidentfixtures import T0, pod
from kubepulse.fixer.allow import AllowList
from kubepulse.fixer.api import FixerApi
from kubepulse.fixer.loop import Fixer
from kubepulse.fixer.metrics import FixerMetrics
from kubepulse.fixer.model import format_time
from kubepulse.fixes.controller import FixController
from kubepulse.fixes.refusals import Approval
from kubepulse.kb.model import KBEntry
from kubepulse.remediation.jobs import JobRefused
from kubepulse.service.cache import ClusterCache
from kubepulse.service.crds import REMEDIATION_FIXES
from kubepulse.service.fixwatch import FixWatch
from kubepulse.service.kube import KubeApiError
from kubepulse.service.settings import parse_settings
from kubepulse.store.db import sqlite_engine, upgrade
from kubepulse.store.repo import Store
from upgradefixtures import Case

from kubefake import FakeKubeClient, merge_patch

FIXES = f"/apis/kubepulse.example.io/v1alpha1/namespaces/{NAMESPACE}/remediationfixes"
LEASE = f"/apis/coordination.k8s.io/v1/namespaces/{NAMESPACE}/leases/kubepulse-fixer"
STEP_S = 2.0
NOT_CACHED = {"remediationfixes", "leases", "secrets", "events", "endpoints", "endpointslices", "things"}


class Clock(fixerfake.Clock):
    """The fixer's clock, at the time of the incidents in `fixfixtures`."""

    def wall(self) -> datetime:
        return T0 + timedelta(seconds=self.seconds)

    def text(self) -> str:
        return format_time(self.wall())


class NotPossible(BaseException):
    """The real API server would refuse this request. No Exception, so core cannot catch it."""


def must(right: bool, text: str = "core sends no such request") -> None:
    if not right:
        raise NotPossible(text)


class CoreApi:
    def __init__(self, server: FixerServer) -> None:
        self.server = server
        self.away = False
        self.calls: list[Call] = []
        self.hooks: list[Callable[[Call, str], None]] = []

    def lose(self, method: str, when: str) -> None:
        """The connection breaks at the next request of this kind: `before` it arrives, or `after`."""
        left = [1]

        def hook(call: Call, now: str) -> None:
            if now == when and left[0] and call.method == method:
                left[0] = 0
                raise KubeApiError(0, "unreachable (ProtocolError)")

        self.hooks.append(hook)

    def request(self, method: str, path: str, **options: Any) -> Any:
        must(options["timeout"] <= 10)
        must(method == "POST" or options.get("retry") is False, "the next round tries again")
        call = Call(len(self.calls), method, path, options.get("query") or {}, options.get("body"))
        self.calls.append(call)
        if self.away:
            raise KubeApiError(0, "unreachable (NewConnectionError)")
        for hook in list(self.hooks):
            hook(call, "before")
        answer = self._answer(method, path, options)
        for hook in list(self.hooks):
            hook(call, "after")
        return copy.deepcopy(answer)

    def _answer(self, method: str, path: str, options: dict[str, Any]) -> Any:
        if path == LEASE:
            must(method == "GET")
            return FakeKubeClient.request(self.server, method, path, **options)
        must(path == FIXES or path.startswith(FIXES + "/"), f"core has no permission for {path}")
        must(not path.endswith("/status"), "only the fixer writes the status")
        body = copy.deepcopy(options.get("body"))
        if method == "POST":
            must("status" not in body)
            must("approval" not in body["spec"], "spec.approval cannot be set at creation")
            self._check(body)
            body["metadata"]["creationTimestamp"] = format_time(self.server.clock.wall())
            return FakeKubeClient.request(self.server, method, path, **{**options, "body": body})
        if method == "PATCH":
            must(options["content_type"] == "application/merge-patch+json")
            must(set(body) == {"spec"})
            self._check_rules(path, body)
        if method == "DELETE":
            stored = FakeKubeClient.request(self.server, "GET", path)
            return self.server.update(stored, event_type="DELETED")
        return FakeKubeClient.request(self.server, method, path, **options)

    def _check(self, fix: dict[str, Any]) -> None:
        try:
            self.server.check(fix)
        except AssertionError as exc:
            raise NotPossible(str(exc)) from None

    def _check_rules(self, path: str, patch: dict[str, Any]) -> None:
        """The CEL rules of the CRD."""
        old = FakeKubeClient.request(self.server, "GET", path)
        new = merge_patch(old, patch)
        self._check(new)
        before, after = old["spec"], new["spec"]
        for fixed in ("trigger", "planHash", "expiresAt", "candidates"):
            must(after[fixed] == before[fixed], f"spec.{fixed} never changes")
        if "approval" in after:
            must((old.get("status") or {}).get("phase", "Pending") != "Pending")
        if "approval" in before:
            must(after["approval"] == before["approval"], "spec.approval never changes")
        if "verdict" in before and after["verdict"] != before["verdict"]:
            must((before["verdict"]["result"], after["verdict"]["result"]) == ("partly_works", "works"))
        if "undoRequest" in before and after["undoRequest"] != before["undoRequest"]:
            must(after["undoRequest"]["count"] > before["undoRequest"]["count"])
        must(after["withdrawn"] or not before["withdrawn"], "a withdrawn plan never comes back")


@dataclass
class Core:
    """One replica."""

    identity: str
    api: CoreApi
    controller: FixController
    cache: ClusterCache
    watch: FixWatch
    published: list[tuple[str, dict[str, Any]]]
    late: bool = False  # its informers do not hear anything new
    behind: bool = False
    ready: bool = True


class Bench:
    def __init__(
        self,
        tmp_path: Path,
        cluster: Iterable[Mapping[str, Any]],
        *,
        answers: Iterable[Any] = (),
        entries: Iterable[KBEntry] = (),
        config: Mapping[str, Any] | None = None,
        **fix: Any,
    ) -> None:
        """`answers` are the model's. Without any the fixed order decides. `fix` is `remediation.fix`."""
        self.clock = Clock()
        self.clock.seconds = 120  # the incidents opened a minute after T0
        self.server = FixerServer(self.clock, cluster)
        self.path = tmp_path / "kubepulse.db"
        engine = sqlite_engine(self.path)
        upgrade(engine)
        self.store = Store(engine, clock=self.clock.text)
        self.model = Answers(*answers)
        self.entries = {entry.id: entry for entry in entries}
        fix = {"enabled": True, "model": bool(self.model.answers), **fix}
        self.config = {"remediation": {"fix": fix, "limits": {"concurrentJobs": 4}}, **(config or {})}
        self.leader = self.another_core()
        self.metrics = FixerMetrics()
        self.fixer = self.another_fixer()
        self.fixer_works = True

    # ------------------------------------------------------------ the programs

    def another_core(self, **fix: Any) -> Core:
        """Core after a start: it knows only the store and the cluster."""
        config = copy.deepcopy(self.config)
        config["remediation"]["fix"] |= fix
        api, cache, watch, published = CoreApi(self.server), ClusterCache(), FixWatch(), []
        core = SimpleNamespace(ready=True, behind=False)
        controller = FixController(
            settings=parse_settings(config),
            store=self.store,
            kube=api,  # type: ignore[arg-type]
            namespace=NAMESPACE,
            watch=watch,
            cluster=cache,
            snapshot=lambda: cache.build_snapshot(context="test", excluded_resources=()),
            kb=lambda: SimpleNamespace(by_id=lambda: self.entries),  # type: ignore[arg-type, return-value]
            provider=lambda: self.model,
            publish=lambda kind, data: published.append((kind, dict(data))),
            ready=lambda: made.ready,
            behind=lambda: made.behind,
            identity=f"core-{self.clock.seconds:.0f}-{id(core)}",
            paused_in_chart=bool(config["remediation"]["fix"].get("paused")),
            clock=self.clock.wall,
            monotonic=self.clock.monotonic,
        )
        made = Core("core", api, controller, cache, watch, published)
        self.look(made)
        return made

    def restart_core(self, **fix: Any) -> Core:
        self.leader = self.another_core(**fix)
        return self.leader

    def another_fixer(self) -> Fixer:
        settings = parse_settings(self.config).remediation.fix
        allowed = AllowList.from_flags(
            settings.namespaces,
            [str(o) for o in settings.objects],
            own_namespace=NAMESPACE,
            max_per_hour=settings.max_per_hour,
        )
        api = FixerApi(self.server, NAMESPACE, may_write=lambda: True)
        return Fixer(api, allowed, self.metrics, wall=self.clock.wall, monotonic=self.clock.monotonic)

    def look(self, core: Core) -> None:
        """What the informers of a core do."""
        if core.late:
            return
        core.cache.server_version = self.server.server_version
        core.cache.discovered = True
        for collection in self.server.collections.values():
            resource = collection.resource
            if resource.plural in NOT_CACHED or resource.group in ("metrics.k8s.io", "events.k8s.io"):
                continue
            if not core.cache.has_resource(resource.name):
                core.cache.register(resource)
            core.cache.replace(resource.name, copy.deepcopy(list(collection.objects.values())))
        held = self.server.collections[(REMEDIATION_FIXES.group, REMEDIATION_FIXES.plural)]
        now = {name: copy.deepcopy(obj) for (_, name), obj in held.objects.items()}
        for name in set(core.watch.names()) - set(now):
            core.watch.apply("remediationfixes", "DELETED", core.watch.get(name) or {})
        core.watch.replace("remediationfixes", now.values())

    def turn(self, core: Core | None = None) -> None:
        """One round of a core that leads, with the planning jobs it starts."""
        core = core or self.leader
        self.look(core)

        async def go() -> None:
            await core.controller.turn()
            await core.controller.idle()

        asyncio.run(go())

    def run(self, seconds: float, *, core: bool = True, fixer: bool = True, every: float = STEP_S) -> Bench:
        end = self.clock.seconds + seconds
        while self.clock.seconds < end:
            if core:
                self.turn()
            if fixer and self.fixer_works:
                self.heartbeat()
                try:
                    while self.fixer.round() == 0:
                        pass
                except Stopped:
                    self.fixer = self.another_fixer()
            self.clock.seconds += every
        return self

    def heartbeat(self) -> None:
        """The fixer renews its Lease all the time while it runs."""
        lease = {"apiVersion": "coordination.k8s.io/v1", "kind": "Lease"}
        lease |= {"metadata": {"name": "kubepulse-fixer", "namespace": NAMESPACE}}
        self.server.add({**lease, "spec": {"renewTime": format_time(self.clock.wall())}})

    def run_until(self, state: str, *, at_most: float = 1200, **options: Any) -> dict[str, Any]:
        end = self.clock.seconds + at_most
        while self.fix()["state"] != state:
            assert self.clock.seconds < end, f"still {self.fix()['state']}: {self.fix()['timeline'][-1]}"
            self.run(STEP_S, **options)
        return self.fix()

    # ------------------------------------------------------------ what there is to fix

    def add_incident(self, world: World) -> Bench:
        self.store.add_changes(world.changes)
        self.store.save_incidents([world.incident])
        self.trigger = ("incident", str(world.incident["id"]))
        return self

    def add_finding(self, case: Case) -> Bench:
        self.entries[case.entry.id] = case.entry
        self.store.sync_runtime_findings(case.entry.id, [case.finding])
        self.trigger = ("finding", str(case.finding["id"]))
        return self

    # ------------------------------------------------------------ what a person does

    def ask(self, core: Core | None = None, *, model: bool = True) -> str:
        controller = (core or self.leader).controller
        stored = asyncio.run(controller.submit(self.trigger, model=model, actor="token", request_id="r-1"))
        self.fix_id = str(stored["id"])
        return self.fix_id

    def approve(self, cid: str | None = None, core: Core | None = None, **changes: Any) -> dict[str, Any]:
        fix = self.fix()
        chosen = cid or fix["choice"]["candidate_id"]
        wanted = {"plan_hash": fix["plan_hash"], "candidate_id": chosen, "stated_name": "Ada", "by": "token"}
        approval = Approval(**{**wanted, **changes})
        return asyncio.run((core or self.leader).controller.approve(self.fix_id, approval))

    def do(self, what: str, core: Core | None = None, **options: Any) -> dict[str, Any]:
        """`reject`, `undo`, `keep` or `acknowledge`."""
        options = {"by": "token", "request_id": "r-2", **options}
        method = getattr((core or self.leader).controller, what)
        answer: dict[str, Any] = asyncio.run(method(self.fix_id, **options))
        return answer

    def plan(self) -> dict[str, Any]:
        """From the request to a plan that waits for its approval."""
        self.ask()
        return self.run_until("awaiting_approval", at_most=60)

    # ------------------------------------------------------------ what happens in the cluster

    def get(self, plural: str, name: str) -> dict[str, Any]:
        for collection in self.server.collections.values():
            if collection.resource.plural == plural:
                found = next((o for (_, n), o in collection.objects.items() if n == name), None)
                if found is not None:
                    return copy.deepcopy(found)
        raise AssertionError(f"there is no {plural} {name}")

    def deploy(
        self, name: str, *, new: int = 3, ready: int = 3, total: int | None = None, pods: Iterable[Any] = ()
    ) -> None:
        """The Deployment controller has got this far with the current version. `pods` replace the ones of
        the Deployment's namespace."""
        obj = self.get("deployments", name)
        obj["status"] = {
            "observedGeneration": obj["metadata"]["generation"],
            "replicas": total if total is not None else max(new, ready),
            "updatedReplicas": new,
            "readyReplicas": ready,
            "availableReplicas": ready,
        }
        self.server.update(obj)
        namespace = obj["metadata"]["namespace"]
        held = self.server.collections.get(("", "pods"))
        for key in [k for k in (held.objects if held else {}) if k[0] == namespace]:
            assert held is not None
            del held.objects[key]
        for new_pod in pods:
            self.server.add(new_pod)

    # ------------------------------------------------------------ what a test looks at

    def fix(self) -> dict[str, Any]:
        found = self.store.get_fix(self.fix_id)
        assert found is not None
        return found

    def states(self) -> list[str]:
        return [step["state"] for step in self.fix()["timeline"]]

    def resource(self) -> dict[str, Any]:
        return self.get("remediationfixes", self.fix_id.replace("_", "-"))

    def phase(self) -> str:
        return str((self.resource().get("status") or {}).get("phase", "Pending"))

    def signals(self) -> dict[str, str]:
        return {s["name"]: s["result"] for s in self.fix()["verification"]["signals"]}

    def audit(self) -> list[tuple[str, str]]:
        """Who did what, the oldest first."""
        rows = [r for r in self.store.list_audit(limit=200) if r["target"].endswith(self.fix_id)]
        return [(r["actor"], r["action"]) for r in reversed(rows)]


# ---------------------------------------------------------------- the usual start: a wrong image (S14)

V1, V2 = "kind-registry:5000/s14-web:v1", "kind-registry:5000/s14-web:v2"
APPLIED = ("kubepulse-fixer", "fix.apply")


def bench(tmp_path: Path, world: World, *namespaces: str, **options: Any) -> Bench:
    options = {"namespaces": list(namespaces), **options}
    return Bench(tmp_path, world.objects, **options).add_incident(world)


def web(tmp_path: Path, **options: Any) -> Bench:
    return bench(tmp_path, s14(), "s14", **options)


def made(tmp_path: Path, **options: Any) -> Bench:
    """S14 with the change made: the image is the old one again."""
    b = web(tmp_path, **options)
    b.plan()
    b.approve()
    b.run_until("verifying", at_most=30)
    return b


def image(b: Bench) -> str:
    found: str = b.get("deployments", "s14-web")["spec"]["template"]["spec"]["containers"][0]["image"]
    return found


def new_pods(count: int = 3, **options: Any) -> list[dict[str, Any]]:
    return [pod(f"again-{i}", uid=f"uid-again-{i}", **options) for i in range(count)]


def refused(ask: Callable[[], Any]) -> JobRefused:
    with pytest.raises(JobRefused) as caught:
        ask()
    return caught.value
