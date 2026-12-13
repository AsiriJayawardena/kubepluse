"""The kubepulse-core supervisor: one object that owns every long-running part of the service.

Every replica:
- runs discovery (at start, then every 10 minutes) and the informers that fill the cluster cache;
- runs the agent-heartbeat informer and turns Lease ages into `agent.silent`/`agent.recovered`;
- serves the API (`kubepulse.api.app`).

The leader (Lease `kubepulse-core-leader` in `POD_NAMESPACE`) also runs:
- the UpgradeAssessment controller;
- scheduled snapshots (`core.snapshots.intervalMinutes`, the newest `core.snapshots.keep` kept);
- the daily audit retention job (`audit.retentionDays`).

Losing the Lease cancels the leader tasks (bounded to 2 s) while reads keep being served.
Shutdown: stop the leader tasks, release the Lease, stop informers, close the SSE streams.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from collections.abc import Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from kubepulse.kb.loader import KnowledgeBase
from kubepulse.service.assessments import AssessmentController
from kubepulse.service.cache import ClusterCache
from kubepulse.service.crds import (
    AGENT_NAMESPACE,
    API_VERSION,
    LEADER_LEASE_NAME,
    UPGRADE_ASSESSMENTS,
)
from kubepulse.service.discovery import ApiResource
from kubepulse.service.events import Broadcaster
from kubepulse.service.heartbeats import HeartbeatTracker
from kubepulse.service.informer import Informer, InformerFactory
from kubepulse.service.kube import KubeApiError, KubeClient, RetryPolicy, server_version
from kubepulse.service.leader import LeaderElector, LeaseClient
from kubepulse.service.metrics import AGENTS
from kubepulse.service.settings import Settings
from kubepulse.service.snapshots import Snapshotter
from kubepulse.store.repo import Store

log = logging.getLogger(__name__)

DISCOVERY_INTERVAL: Final = 600.0
LEADER_STOP_TIMEOUT: Final = 2.0
HEARTBEAT_EVAL_INTERVAL: Final = 5.0
AUDIT_RETENTION_INTERVAL: Final = 86400.0
AGENT_LEASES: Final = ApiResource(
    "coordination.k8s.io", "v1", "leases", "Lease", True, frozenset({"list", "watch"})
)
AGENT_LEASES_NAME: Final = f"leases.coordination.k8s.io@{AGENT_NAMESPACE}"


class NotInstalledError(RuntimeError):
    """A KubePulse CRD that the request needs is not served by the cluster."""


@dataclass
class RuntimeOptions:
    """Process options that are not Helm values (CLI flags and the downward API)."""

    data_dir: Path
    namespace: str | None
    identity: str
    context: str | None = None
    leader_elect: bool = True
    discovery_interval: float = DISCOVERY_INTERVAL
    heartbeat_eval_interval: float = HEARTBEAT_EVAL_INTERVAL
    informer_kwargs: dict[str, Any] = field(default_factory=dict)


@dataclass
class Readiness:
    ready: bool
    checks: dict[str, Any]


class CoreService:
    def __init__(
        self,
        settings: Settings,
        options: RuntimeOptions,
        kube: KubeClient,
        store: Store,
        kb: KnowledgeBase,
    ) -> None:
        self.settings = settings
        self.options = options
        self.kube = kube
        self.store = store
        self.kb = kb
        self.cache = ClusterCache()
        self.broadcaster = Broadcaster()
        self.heartbeats = HeartbeatTracker(settings.agent.heartbeat_seconds)
        self.factory = InformerFactory(
            kube,
            self.cache,
            excluded=settings.excluded_resources(),
            register=self.cache.register,
            unregister=self.cache.unregister,
            informer_kwargs=options.informer_kwargs,
        )
        self.heartbeat_informer: Informer | None = None
        if settings.agent.enabled:
            self.heartbeat_informer = Informer(
                kube,
                AGENT_LEASES,
                self.heartbeats,
                name=AGENT_LEASES_NAME,
                namespace=AGENT_NAMESPACE,
                **options.informer_kwargs,
            )
        self.snapshotter = Snapshotter(
            self.cache,
            store,
            options.data_dir,
            keep=settings.core.snapshots.keep,
            context=options.context,
            excluded=settings.core.watch.exclude_resources,
        )
        self.assessments = AssessmentController(
            cache=self.cache,
            store=store,
            kube=kube,
            kb=lambda: self.kb,
            snapshotter=self.snapshotter,
            publish=self.publish,
        )
        self.elector: LeaderElector | None = None
        self.discovered = asyncio.Event()
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[Any]] = []
        self._leader_tasks: list[asyncio.Task[Any]] = []
        self._loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------ events

    def publish(self, event_type: str, data: Any) -> None:
        """Publish an SSE event from the event loop or from any thread."""
        loop = self._loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is not None and running is not loop:
            self.broadcaster.publish_threadsafe(loop, event_type, data)
        else:
            self.broadcaster.publish(event_type, data)

    # ------------------------------------------------------------ lifecycle

    def _spawn(self, coro: Coroutine[Any, Any, Any], name: str, *, leader: bool = False) -> None:
        task = asyncio.create_task(coro, name=name)
        (self._leader_tasks if leader else self._tasks).append(task)

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._spawn(self._discovery_loop(), "discovery")
        if self.heartbeat_informer is not None:
            self.heartbeat_informer.start()
            self._spawn(self._heartbeat_loop(), "heartbeats")
        if self.options.leader_elect:
            if not self.options.namespace:
                raise RuntimeError("leader election needs the pod namespace (POD_NAMESPACE or --namespace)")
            self.elector = LeaderElector(
                LeaseClient(self.kube, self.options.namespace, LEADER_LEASE_NAME),
                self.options.identity,
                on_started=self._start_leading,
                on_stopped=self._stop_leading,
            )
            self._spawn(self.elector.run(self._stop), "leader-election")
        else:
            await self._start_leading()

    async def stop(self) -> None:
        self._stop.set()
        await self._stop_leading()
        tasks, self._tasks = self._tasks, []
        if tasks:
            # The loops end on their own once _stop is set; the elector releases the Lease on its way out.
            _, pending = await asyncio.wait(tasks, timeout=5.0)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.wait(pending, timeout=1.0)
        await asyncio.to_thread(self.factory.stop)
        if self.heartbeat_informer is not None:
            self.heartbeat_informer.stop()
        self.broadcaster.close()

    @property
    def is_leader(self) -> bool:
        if not self.options.leader_elect:
            return True
        return self.elector is not None and self.elector.is_leader

    async def _start_leading(self) -> None:
        if self._leader_tasks:
            return
        self._spawn(self.assessments.run(), "assessment-controller", leader=True)
        self._spawn(self._snapshot_loop(), "snapshot-scheduler", leader=True)
        self._spawn(self._retention_loop(), "retention", leader=True)

    async def _stop_leading(self) -> None:
        tasks, self._leader_tasks = self._leader_tasks, []
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=LEADER_STOP_TIMEOUT)

    # ------------------------------------------------------------ loops

    async def _sleep(self, seconds: float) -> bool:
        """Sleep unless stopping; True when the service is stopping."""
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self._stop.wait(), timeout=seconds)
        return self._stop.is_set()

    async def refresh_discovery(self) -> None:
        self.cache.server_version = await asyncio.to_thread(server_version, self.kube)
        started, stopped = await asyncio.to_thread(self.factory.refresh)
        self.cache.discovery_warnings = list(self.factory.warnings)
        if started or stopped:
            log.info("discovery: %d informers started, %d stopped", len(started), len(stopped))
        self.cache.discovered = True
        self.discovered.set()

    async def _discovery_loop(self) -> None:
        backoff = RetryPolicy(attempts=1_000_000, base_seconds=2.0, max_seconds=60.0)
        failures = 0
        while not self._stop.is_set():
            try:
                await self.refresh_discovery()
                failures = 0
                delay = self.options.discovery_interval
            except KubeApiError as exc:
                failures += 1
                delay = backoff.delay(min(failures, 6))
                log.warning("discovery failed (%s); retrying in %.0fs", exc.status, delay)
            if await self._sleep(delay):
                return

    def node_names(self) -> list[str]:
        return sorted(
            str((n.get("metadata") or {}).get("name"))
            for n in self.cache.list_objects("nodes")
            if n.get("metadata")
        )

    async def _heartbeat_loop(self) -> None:
        while not self._stop.is_set():
            nodes = self.node_names()
            for transition in self.heartbeats.evaluate(nodes):
                if transition.state == "silent":
                    self.publish(
                        "agent.silent", {"node": transition.node, "lease_age_seconds": transition.age_seconds}
                    )
                elif transition.previous == "silent":
                    self.publish("agent.recovered", {"node": transition.node, "state": transition.state})
            for state, count in self.heartbeats.summary(nodes).items():
                AGENTS.labels(state=state).set(count)
            if await self._sleep(self.options.heartbeat_eval_interval):
                return

    async def _snapshot_loop(self) -> None:
        interval = self.settings.core.snapshots.interval_minutes * 60.0
        if interval <= 0:
            return
        while True:
            if self.cache.synced():
                try:
                    await asyncio.to_thread(self.snapshotter.take, "scheduled")
                except Exception:
                    log.exception("scheduled snapshot failed")
                await asyncio.sleep(interval)
            else:
                await asyncio.sleep(2.0)

    async def _retention_loop(self) -> None:
        while True:
            if self.settings.audit.enabled:
                try:
                    removed = await asyncio.to_thread(
                        self.store.prune_audit, self.settings.audit.retention_days
                    )
                    if removed:
                        log.info("audit retention removed %d rows", removed)
                except Exception:
                    log.exception("audit retention failed")
            await asyncio.sleep(AUDIT_RETENTION_INTERVAL)

    # ------------------------------------------------------------ queries used by the API

    async def readiness(self) -> Readiness:
        pending = self.cache.pending()
        informers_ok = self.discovered.is_set() and self.cache.synced()
        heartbeat_ok = self.heartbeat_informer is None or self.heartbeat_informer.synced.is_set()
        try:
            store_ok = await asyncio.wait_for(asyncio.to_thread(self.store.ping), timeout=5.0)
        except Exception:  # noqa: BLE001 - any store failure means not ready
            store_ok = False
        checks: dict[str, Any] = {
            "informers": {
                "synced": informers_ok and heartbeat_ok,
                "resources": len(self.cache.resources()),
                "pending": pending[:20] + ([] if heartbeat_ok else [AGENT_LEASES_NAME]),
            },
            "store": {"ok": store_ok},
            # The metrics store is checked once the runtime track configures a query endpoint.
            "metrics_store": {"ok": True, "checked": False},
            "leader": self.is_leader,
        }
        return Readiness(informers_ok and heartbeat_ok and store_ok, checks)

    async def create_assessment(
        self, *, target_version: str, scope: str, namespaces: list[str], include_readiness: bool
    ) -> str:
        """Create an UpgradeAssessment object; the leader's controller runs it. Returns its name."""
        if not self.cache.has_resource(UPGRADE_ASSESSMENTS.name):
            raise NotInstalledError("the UpgradeAssessment CRD is not installed in this cluster")
        name = f"ua-{target_version.replace('.', '-')}-{secrets.token_hex(4)}"
        spec: dict[str, Any] = {
            "targetVersion": target_version,
            "scope": scope,
            "includeReadiness": include_readiness,
        }
        if scope == "namespaces":
            spec["namespaces"] = namespaces
        body = {
            "apiVersion": API_VERSION,
            "kind": "UpgradeAssessment",
            "metadata": {"name": name, "labels": {"app.kubernetes.io/managed-by": "kubepulse-api"}},
            "spec": spec,
        }
        await asyncio.to_thread(
            self.kube.request, "POST", UPGRADE_ASSESSMENTS.path(), body=body, timeout=10.0
        )
        await asyncio.to_thread(
            self.store.upsert_assessment,
            name,
            target_version=target_version,
            scope=scope,
            namespaces=namespaces if scope == "namespaces" else [],
            include_readiness=include_readiness,
            phase="Pending",
        )
        return name


def default_identity(pod_name: str | None) -> str:
    """The leader-election identity: the pod name plus a random suffix (unique per process)."""
    return f"{pod_name or 'kubepulse-core'}-{secrets.token_hex(3)}"
