"""The kubepulse-core supervisor: one object that owns every long-running part of the service.

Every replica:
- runs discovery (at start, then every 10 minutes) and the informers that fill the cluster cache;
- runs the agent-heartbeat informer and turns Lease ages into `agent.silent`/`agent.recovered`;
- builds change records from cache events (`service.journal`; a follower keeps a short window);
- runs the remediation jobs it accepts (`remediation.jobs`: advise only, limits counted in the
  store, interrupted jobs failed on stop, jobs a crashed process left behind swept at start-up),
  and the incident analysis jobs it accepts (`remediation.analysis_jobs`, the same rules);
- takes requests and decisions about fixes (`fixes.controller`); what follows from them is the leader's;
- pings the metrics store in the background; `/readyz` only reads the last result. Every PromQL
  request reaches the store by its Service's ClusterIP from the cache when the URL names one, else
  by DNS with the last good answer kept (`service/storeaddress.py`), so a DNS outage does not cut
  core off from the store. Requests to the model provider do the same (`service/provideraddress.py`);
- re-reads the runtime settings overrides every 10 s (`service/overrides.py`, config.md "Runtime
  overrides") and applies the `live` keys to the remediation and analysis jobs; `restart` keys were
  applied when serve.py built this object;
- watches its own event loop (`service.loopwatch`: lag metric, stall watchdog, GC pauses);
- serves the API (`kubepulse.api.app`).

Nothing blocking runs on the event loop: store, file, PromQL and CPU-heavy work goes through
`asyncio.to_thread` (a 32-thread default executor), health pings through their own two threads.

The leader (Lease `kubepulse-core-leader` in `POD_NAMESPACE`) also runs:
- the UpgradeAssessment controller;
- the change journal's writer (`core.changes`), which stores records and publishes `change.recorded`;
- the runtime evaluation loop (`service/detections.py`): detections stored and published as
  `detection.created`, on one worker thread, only with a metrics store configured; the same loop
  tracks rollouts (`service/rollouts.py`: RolloutMonitor creation in autoDetect mode, the rollout
  context, recommendations, CR status; tracked without a metrics store too);
- the incident controller (`service/incidents.py`, when `incidents.enabled`): every 15 s on one
  worker thread, incidents stored and published as `incident.opened`, `incident.updated` and
  `incident.resolved`, agent problems stored as findings; with `incidents.explain: auto`, an
  incident that opens (or rises) at high or critical starts one analysis job;
- the rounds of the fix controller (`fixes/controller.py`, ADR-0011): it plans, sends an approval to the
  fixer, judges whether the change worked and asks for the undo. With `remediation.fix.enabled` off it
  only ends what an earlier run left open, without a request to the API server;
- the Events store (`service/eventstore.py`, always on): a watch on `events.k8s.io/v1` Events,
  scrubbed and merged into the store in batches; it feeds incident signals and pack E items;
- scheduled snapshots (`core.snapshots.intervalMinutes`, the newest `core.snapshots.keep` kept);
- the daily retention job: remediation and analysis jobs past their deadline (failed as
  interrupted), audit, provider calls, finished remediation and analysis jobs and ended fixes
  (`audit.retentionDays`), changes
  (`core.changes.retentionDays`), detections and finished rollouts
  (`intelligence.runtime.detectionRetentionDays`), resolved incidents (`incidents.retentionDays`),
  Kubernetes Events (`collection.events.retentionDays`).

Losing the Lease cancels the leader tasks (bounded to 2 s) while reads keep being served. A new term
waits for the previous term's tasks to finish first, so two journal runs never overlap.

Background loops (discovery, heartbeats, elector, informers) survive any exception: they log the
class name only and back off. `/readyz` reports a loop that has stopped (not ready) or is failing
persistently (`checks.loops`).
Shutdown: stop the leader tasks, release the Lease, stop informers, close the SSE streams.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import logging
import secrets
import threading
import time
from collections.abc import Callable, Coroutine, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from kubepulse.fixes.controller import FixController
from kubepulse.fixes.policy import same_node
from kubepulse.kb.loader import KnowledgeBase
from kubepulse.remediation.analysis_jobs import AnalysisJobs, auto_worthy
from kubepulse.remediation.credentials import ApiKeyFile, git_token_file
from kubepulse.remediation.incident import IncidentPackInputs
from kubepulse.remediation.jobs import RemediationJobs
from kubepulse.remediation.pullrequests import PullRequests
from kubepulse.service.assessments import AssessmentController, SpecError, parse_spec
from kubepulse.service.cache import CacheEvent, ClusterCache
from kubepulse.service.clustermap import Behind, MapInputs, MapService, read_inputs, resources_read
from kubepulse.service.crds import (
    AGENT_NAMESPACE,
    API_VERSION,
    GROUP,
    LEADER_LEASE_NAME,
    NODE_REPORTS,
    REMEDIATION_FIXES,
    RERUN_ANNOTATION,
    UPGRADE_ASSESSMENTS,
)
from kubepulse.service.detections import DetectionLoop
from kubepulse.service.discovery import ApiResource
from kubepulse.service.events import Broadcaster
from kubepulse.service.eventstore import EventStore
from kubepulse.service.fixwatch import FixWatch
from kubepulse.service.heartbeats import HeartbeatTracker
from kubepulse.service.incidents import IncidentController, analysis_inputs
from kubepulse.service.informer import PERSISTENT_FAILURES, Informer, InformerFactory
from kubepulse.service.journal import ChangeRecorder
from kubepulse.service.kube import KubeApiError, KubeClient, RetryPolicy, server_version
from kubepulse.service.largecluster import LargeClusterMode
from kubepulse.service.leader import PERSISTENT_ERRORS, LeaderElector, LeaseClient
from kubepulse.service.loopwatch import LoopWatch, install_gc_timing
from kubepulse.service.metrics import AGENTS
from kubepulse.service.metrics_auth import BasicAuthFiles
from kubepulse.service.overrides import OverrideState, check_change
from kubepulse.service.probereports import ProbeReports, max_age_seconds
from kubepulse.service.promql import PromqlClient
from kubepulse.service.provideraddress import ProviderAddress
from kubepulse.service.rollouts import NodeHistory, RolloutTracker, cache_node_labels
from kubepulse.service.series import PING_INTERVAL, SeriesService, next_availability_check
from kubepulse.service.settings import Settings
from kubepulse.service.snapshots import Snapshotter
from kubepulse.service.storeaddress import StoreAddress
from kubepulse.service.trim import is_metadata_only
from kubepulse.snapshot.formats import utc_now
from kubepulse.snapshot.model import Snapshot
from kubepulse.store.repo import Store

log = logging.getLogger(__name__)

DISCOVERY_INTERVAL: Final = 600.0
WORKER_THREADS: Final = 32  # the default executor: blocking calls that mostly wait (store, PromQL, files)
STORE_PING_TIMEOUT: Final = 2.0
LEADER_STOP_TIMEOUT: Final = 2.0
PREVIOUS_TERM_TIMEOUT: Final = 10.0
PERSISTENT_DISCOVERY_FAILURES: Final = 5
HEARTBEAT_EVAL_INTERVAL: Final = 5.0
# How long core must be cut off before the map and the overview say so. Slow leader-election rounds can be
# 10 s apart, and an informer lists again within seconds after a watch that broke.
BEHIND_AFTER_S: Final = 15.0
RETENTION_INTERVAL: Final = 86400.0
SETTINGS_REFRESH_INTERVAL: Final = 10.0  # every replica re-reads the runtime overrides (api.md "Settings")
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
    discovery_backoff: RetryPolicy = field(
        default_factory=lambda: RetryPolicy(attempts=1_000_000, base_seconds=2.0, max_seconds=60.0)
    )
    # The provider API key file (`--llm-api-key-file`); None: requests carry no key.
    llm_api_key_file: Path | None = None
    # The Git host token file of pull-request mode (`--gitops-token-file`); None: no token.
    gitops_token_file: Path | None = None
    # The metrics-store credentials directory (`--metrics-auth-dir`); None: no Authorization header.
    metrics_auth_dir: Path | None = None
    # Core's own pod (`POD_NAME`), to tell whether the model runs on the same node; None: not known.
    pod_name: str | None = None


@dataclass(frozen=True)
class AssessmentRequest:
    """Result of `create_assessment`: the id, and whether an existing object was rerun."""

    id: str
    rerun: bool


def assessment_key(parsed: dict[str, Any]) -> tuple[str, str, tuple[str, ...], bool]:
    """What makes two UpgradeAssessments the same request (api.md, POST /assessments)."""
    return (
        parsed["target_version"],
        parsed["scope"],
        tuple(sorted(parsed["namespaces"])),
        bool(parsed["include_readiness"]),
    )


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
        promql: PromqlClient | None = None,
        *,
        overrides: OverrideState | None = None,
    ) -> None:
        """`settings` is the configuration in effect at start-up: the file plus the runtime
        overrides `overrides` applied (serve.py resolves them before building core, so `restart` keys
        reach the detectors and the incident engine). Without `overrides`, `settings` is the file.
        Raises NotAllowedError when `remediation.fix` allows what no fixer may change."""
        self.settings = settings
        self.overrides = overrides or OverrideState(settings)
        self.started_at = utc_now()
        self._settings_lock = asyncio.Lock()
        self.options = options
        self.kube = kube
        self.store = store
        self.kb = kb
        # Large-cluster mode (config.md, "Large-cluster mode (core)"): counted from the cache's Nodes;
        # it trims and compacts the cache and changes how the evaluation loop queries.
        self.large_cluster = LargeClusterMode(settings.core.large_cluster)
        self.cache = ClusterCache(large=self.large_cluster)
        url = settings.collection.prometheus_url.strip()
        # How the store's host is reached without cluster DNS (config.md, "Reaching the metrics
        # store"): its Service from the cache, else DNS with the last good answer kept.
        self.store_address: StoreAddress | None = None
        if promql is None and url:
            auth = BasicAuthFiles(options.metrics_auth_dir) if options.metrics_auth_dir else None
            self.store_address = StoreAddress.from_settings(
                url, settings.collection.store_address, objects=self.cache
            )
            promql = PromqlClient(
                url, auth=auth.header if auth is not None else None, route=self.store_address
            )
        self.series = SeriesService(promql)
        self.broadcaster = Broadcaster()
        self.heartbeats = HeartbeatTracker(settings.agent.heartbeat_seconds)
        self.factory = InformerFactory(
            kube,
            self.cache,
            excluded=settings.excluded_resources(),
            register=self.cache.register,
            unregister=self.cache.unregister,
            informer_kwargs=options.informer_kwargs,
            metadata_only=self._metadata_only,
        )
        # Attached before any informer starts: every list and Node add or delete recounts the Nodes.
        self.cache.add_listener(self._count_nodes)
        self.large_cluster.on_change(self._large_cluster_switched)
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
        # RemediationFix objects: in core's own namespace, and only with the switch (service/fixwatch.py).
        self.fix_watch = FixWatch()
        self.fix_informer: Informer | None = None
        if settings.remediation.fix.enabled:
            if not options.namespace:
                raise RuntimeError("approved fixes need the pod namespace (POD_NAMESPACE or --namespace)")
            self.fix_informer = Informer(
                kube,
                REMEDIATION_FIXES,
                self.fix_watch,
                name=f"{REMEDIATION_FIXES.name}@{options.namespace}",
                namespace=options.namespace,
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
        # Attached before any informer starts, so the first list of every resource is seen as the
        # baseline. Every replica builds records; only the leader's `run` writes them.
        self.journal = ChangeRecorder(store=store, publish=self.publish, config=settings.core.changes)
        self.cache.add_listener(self.journal.on_cache_event)
        # Node-list snapshots for the rollout context, on every replica (a leader change keeps them).
        # The cache gives the current labels of a key an upgraded selector starts to name.
        self.rollout_history = NodeHistory(node_labels=lambda: cache_node_labels(self.cache))
        self.cache.add_listener(self.rollout_history.on_cache_event)
        # The probe ratios of recent NodeReports, on every replica, for the NodeReport fallback
        # (data-formats §5): the detection loop fills store gaps of the probe features from them.
        self.probe_reports = ProbeReports(
            max_age_seconds=max_age_seconds(settings.agent.report_seconds, settings.agent.heartbeat_seconds)
        )
        self.cache.add_listener(self.probe_reports.on_cache_event)
        self.rollouts: RolloutTracker | None = None
        if settings.intelligence.runtime.enabled:
            self.rollouts = RolloutTracker(
                settings.intelligence.runtime,
                cache=self.cache,
                store=store,
                kube=kube,
                history=self.rollout_history,
                publish=self.publish,
            )
        # How the model provider's host is reached without cluster DNS (config.md, "Reaching the model
        # provider"): one instance, so a provider rebuilt by a runtime override keeps its DNS answer.
        provider = settings.remediation.provider
        self.provider_address = ProviderAddress.from_settings(
            provider.base_url, provider.address, objects=self.cache
        )
        # Advise-only remediation jobs (ADR-0005): read the cache and the KB, never write to a cluster.
        self.remediations = RemediationJobs(
            settings=settings,
            store=store,
            snapshot=self._remediation_snapshot,
            kb=lambda: self.kb,
            publish=self.publish,
            ready=lambda: self.discovered.is_set() and self.cache.synced(),
            identity=options.identity,
            api_key=ApiKeyFile(options.llm_api_key_file),
            route=self.provider_address,
        )
        # Pull-request mode (api.md "Pull requests"): reads the cache and the store, talks to the
        # configured Git host only, and never writes to a cluster.
        self.pull_requests = PullRequests(
            settings=settings,
            store=store,
            snapshot=self._remediation_snapshot,
            publish=self.publish,
            token=git_token_file(options.gitops_token_file),
        )
        # Always-on runtime evaluation (service/detections.py). Raises DetectorConfigError on a bad
        # `intelligence.runtime.detectors` list, so core refuses to start.
        self.detections = DetectionLoop(
            settings.intelligence.runtime,
            store=store,
            promql=promql,
            heartbeats=self.heartbeats,
            node_names=self.node_names,
            drain_states=self.drain_states,
            publish=self.publish,
            cluster=settings.global_.cluster_name or "default",
            data_dir=options.data_dir,
            rollouts=self.rollouts,
            fallback=self.probe_reports,
            large_cluster=self.large_cluster,
        )
        # The Events store (service/eventstore.py; data-formats §10): leader only, always on. It
        # feeds the incident controller's Event signals and the analysis packs' E items.
        self.events_store = EventStore(
            settings.collection.events,
            kube=kube,
            store=store,
            informer_kwargs=options.informer_kwargs,
        )
        # The incident controller (service/incidents.py): leader only, one worker thread. Its events
        # go through `_incident_event`, which also starts automatic analyses (`incidents.explain`).
        self.incidents = IncidentController(
            settings,
            cache=self.cache,
            store=store,
            heartbeats=self.heartbeats,
            publish=self._incident_event,
            events=self.events_store.signal_rows,
        )
        # Advise-only incident analysis jobs (ADR-0009): the same provider objects as remediation.
        self.analyses = AnalysisJobs(
            settings=settings,
            store=store,
            inputs=self._analysis_inputs,
            publish=self.publish,
            ready=lambda: self.discovered.is_set() and self.cache.synced(),
            identity=options.identity,
            providers=self.remediations.providers,
            default_provider=self.remediations.default_provider,
        )
        # Approved fixes (ADR-0011): core plans, passes on a person's approval, judges and asks for the undo.
        # It writes only its own RemediationFix objects. The fixer, another program, changes the workload.
        self.fixes = FixController(
            settings=settings,
            store=store,
            kube=kube,
            namespace=options.namespace,
            watch=self.fix_watch,
            cluster=self.cache,
            snapshot=self._remediation_snapshot,
            kb=lambda: self.kb,
            provider=lambda: self.remediations.providers[self.remediations.default_provider],
            publish=self.publish,
            ready=lambda: self.discovered.is_set() and self.cache.synced(),
            behind=lambda: self.behind() is not None,
            same_node=self._model_on_own_node,
            identity=options.identity,
            paused_in_chart=self.overrides.config.remediation.fix.paused,
        )
        self._auto_analyses: set[concurrent.futures.Future[str | None]] = set()
        self.elector: LeaderElector | None = None
        self.map = MapService(self._map_inputs, large=lambda: self.large_cluster.active)
        self.discovered = asyncio.Event()
        self._stop = asyncio.Event()
        self._tasks: list[asyncio.Task[Any]] = []
        self._leader_tasks: list[asyncio.Task[Any]] = []
        self._lingering: list[asyncio.Task[Any]] = []  # previous-term tasks that outlived their stop
        self._loop: asyncio.AbstractEventLoop | None = None
        self.discovery_failures = 0
        # Event-loop health (`service/loopwatch.py`): lag metric, stall watchdog, GC pauses.
        self.loopwatch = LoopWatch()
        self._loopwatch_task: asyncio.Task[None] | None = None
        # Health checks get their own threads (made in `start`), so a busy default executor (store
        # writes, PromQL queries, snapshots) can never queue a probe's store or metrics ping.
        self._health_executor: ThreadPoolExecutor | None = None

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

    def _incident_event(self, event_type: str, data: Any) -> None:
        """An incident controller event (from its worker thread): published, and with
        `incidents.explain: auto` an automatic analysis for a high or critical incident."""
        self.publish(event_type, data)
        if self.settings.incidents.explain != "auto" or not isinstance(data, Mapping):
            return
        loop = self._loop
        if loop is None or loop.is_closed() or not auto_worthy(event_type, data):
            return
        future = asyncio.run_coroutine_threadsafe(self.analyses.auto(str(data.get("id") or "")), loop)
        self._auto_analyses.add(future)
        future.add_done_callback(self._auto_analyses.discard)

    def _analysis_inputs(self, incident_id: str) -> IncidentPackInputs | None:
        """An incident analysis pack's inputs from the store and this replica's cache (blocking)."""
        return analysis_inputs(
            self.store, self.cache, self.heartbeats, self.kb, incident_id, events=self.events_store.rows_about
        )

    def _model_on_own_node(self) -> bool | None:
        own = self.options
        pod = (own.namespace, own.pod_name) if own.namespace and own.pod_name else None
        return same_node(self.settings.remediation.provider.base_url, self.cache, pod)

    # ------------------------------------------------------------ lifecycle

    def _spawn(self, coro: Coroutine[Any, Any, Any], name: str, *, leader: bool = False) -> None:
        task = asyncio.create_task(coro, name=name)
        (self._leader_tasks if leader else self._tasks).append(task)

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if self.settings.log_patterns_without_logs:
            log.warning(
                "remediation.grounding.logPatterns has no effect: it needs agent.logTemplates.enabled"
            )
        # Blocking work runs through `asyncio.to_thread`; the default pool (cpu + 4 threads, and a
        # CPU-limited pod sees the node's CPUs) is too small for calls that mostly wait.
        self._loop.set_default_executor(
            ThreadPoolExecutor(max_workers=WORKER_THREADS, thread_name_prefix="kubepulse-worker")
        )
        self._health_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="kubepulse-health")
        install_gc_timing()
        self._loopwatch_task = asyncio.create_task(self.loopwatch.run(), name="loop-watch")
        try:
            # Jobs a crashed process left queued or running would keep "Suggest a fix" busy.
            await self.remediations.sweep(at_startup=True)
        except Exception as exc:  # noqa: BLE001 - the retention job and the next POST sweep again
            log.warning("remediation start-up sweep failed (%s)", exc.__class__.__name__)
        try:
            await self.analyses.sweep(at_startup=True)  # the same for "Explain with AI"
        except Exception as exc:  # noqa: BLE001 - the retention job and the next POST sweep again
            log.warning("analysis start-up sweep failed (%s)", exc.__class__.__name__)
        self._spawn(self._discovery_loop(), "discovery")
        self._spawn(self._settings_loop(), "settings-overrides")
        if self.series.configured:
            self._spawn(self._availability_loop(), "feature-availability")
            self._spawn(self._metrics_ping_loop(), "metrics-store-ping")
        if self.heartbeat_informer is not None:
            self.heartbeat_informer.start()
            self._spawn(self._heartbeat_loop(), "heartbeats")
        if self.fix_informer is not None:
            self.fix_informer.start()
        if self.options.leader_elect:
            if not self.options.namespace:
                raise RuntimeError("leader election needs the pod namespace (POD_NAMESPACE or --namespace)")
            self.elector = LeaderElector(
                LeaseClient(self.kube, self.options.namespace, LEADER_LEASE_NAME),
                self.options.identity,
                on_started=self._start_leading,
                on_stopped=self._stop_leading,
                on_contact=self.heartbeats.contact,
            )
            self._spawn(self.elector.run(self._stop), "leader-election")
        else:
            await self._start_leading()

    def _remediation_snapshot(self) -> Snapshot:
        """The current cache as a snapshot, for a remediation pack (blocking; not written to disk)."""
        return self.cache.build_snapshot(
            context=self.options.context, excluded_resources=self.settings.core.watch.exclude_resources
        )

    async def stop(self) -> None:
        self._stop.set()
        await self.remediations.stop()
        for future in list(self._auto_analyses):
            future.cancel()
        await self.analyses.stop()
        await self._stop_leading()
        self.detections.close()
        self.incidents.close()
        self.events_store.close()
        tasks, self._tasks = self._tasks, []
        if tasks:
            # The loops end on their own once _stop is set; the elector releases the Lease on its way out.
            _, pending = await asyncio.wait(tasks, timeout=5.0)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.wait(pending, timeout=1.0)
        await asyncio.to_thread(self.factory.stop)
        for informer in self._own_informers():
            informer.stop()
        self.broadcaster.close()
        if self._loopwatch_task is not None:
            self._loopwatch_task.cancel()
            await asyncio.wait([self._loopwatch_task], timeout=1.0)
            self._loopwatch_task = None
        self.loopwatch.stop()
        self.map.close()
        if self._health_executor is not None:
            self._health_executor.shutdown(wait=False, cancel_futures=True)
            self._health_executor = None

    def _own_informers(self) -> list[Informer]:
        """The informers that do not feed the cluster cache."""
        return [i for i in (self.heartbeat_informer, self.fix_informer) if i is not None]

    def _map_inputs(self) -> MapInputs:
        """What the cluster map is built from. Blocking: it reads the store."""
        return read_inputs(
            self.cache,
            self.store,
            self.kb,
            now=datetime.now(UTC),
            agent=lambda node: self.heartbeats.status(node).state,
            own_namespaces=frozenset(ns for ns in (self.options.namespace, AGENT_NAMESPACE) if ns),
            behind=self.behind(),
        )

    def behind(self) -> Behind | None:
        """Since when the map and the overview show the past (api.md "Map"), None while core follows the
        cluster. A resource core never listed is not among them: it is `unread`."""
        lost = self.heartbeats.unanswered_since(BEHIND_AFTER_S)
        if lost is not None:
            return Behind(datetime.fromtimestamp(lost, UTC))
        shown, before = resources_read(self.cache), time.time() - BEHIND_AFTER_S
        failing = {
            name: since
            for name, informer in list(self.factory.informers.items())
            if (since := informer.failing_since) is not None
            and since < before
            and name in shown
            and self.cache.count(name) is not None
        }
        if not failing:
            return None
        return Behind(datetime.fromtimestamp(min(failing.values()), UTC), tuple(sorted(failing)))

    async def _health_call[T](self, fn: Callable[[], T], timeout: float) -> T:
        """`fn` on the health threads (the default executor before `start`), bounded by `timeout`."""
        loop = asyncio.get_running_loop()
        return await asyncio.wait_for(loop.run_in_executor(self._health_executor, fn), timeout=timeout)

    @property
    def is_leader(self) -> bool:
        if not self.options.leader_elect:
            return True
        return self.elector is not None and self.elector.is_leader

    async def _start_leading(self) -> None:
        if self._leader_tasks:
            return
        # A cancelled task may still be finishing a store write; its cleanup must not run under the
        # new term's state.
        lingering, self._lingering = self._lingering, []
        pending = [t for t in lingering if not t.done()]
        if pending:
            await asyncio.wait(pending, timeout=PREVIOUS_TERM_TIMEOUT)
            self._lingering = [t for t in pending if not t.done()]
        self._spawn(self.assessments.run(), "assessment-controller", leader=True)
        if self.journal.enabled:
            self._spawn(self.journal.run(), "change-journal", leader=True)
        if self.detections.active:
            self._spawn(self.detections.run(), "runtime-detections", leader=True)
        if self.incidents.enabled:
            self._spawn(self.incidents.run(), "incident-controller", leader=True)
        self._spawn(self.fixes.run(), "fixes", leader=True)
        self._spawn(self.events_store.run(), "events-store", leader=True)
        self._spawn(self._snapshot_loop(), "snapshot-scheduler", leader=True)
        self._spawn(self._retention_loop(), "retention", leader=True)

    async def _stop_leading(self) -> None:
        tasks, self._leader_tasks = self._leader_tasks, []
        for task in tasks:
            task.cancel()
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=LEADER_STOP_TIMEOUT)
            self._lingering.extend(pending)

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
        backoff = self.options.discovery_backoff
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
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop must survive anything but a stop
                failures += 1
                delay = backoff.delay(min(failures, 6))
                log.warning("discovery: unexpected %s; retrying in %.0fs", exc.__class__.__name__, delay)
            self.discovery_failures = failures
            if await self._sleep(delay):
                return

    def node_names(self) -> list[str]:
        return sorted(
            str((n.get("metadata") or {}).get("name"))
            for n in self.cache.list_objects("nodes")
            if n.get("metadata")
        )

    # ------------------------------------------------------------ large-cluster mode

    def _metadata_only(self, resource: ApiResource) -> bool:
        """Whether an informer asks for PartialObjectMetadata now (data-formats §1, "Large-cluster mode")."""
        return self.large_cluster.active and is_metadata_only(resource.group, resource.kind)

    def _count_nodes(self, event: CacheEvent) -> None:
        """Cache listener (informer thread): recount the Nodes after a list or an add or delete."""
        if event.resource != "nodes" or (event.type == "MODIFIED" and not event.initial):
            return
        count = self.cache.count("nodes")
        if count is not None:
            self.large_cluster.observe(count)

    def _large_cluster_switched(self, active: bool) -> None:
        """On: compact what is cached (a worker thread) and relist the metadata-only resources.
        Off: relist everything, so the cache holds full reduced objects again (config.md)."""
        if active:

            def compact() -> None:
                try:
                    replaced = self.cache.compact_all()
                    log.info("large-cluster mode: %d cached objects trimmed and compacted", replaced)
                except Exception as exc:  # noqa: BLE001 - objects keep their form until updated
                    log.warning("large-cluster mode: compaction failed (%s)", exc.__class__.__name__)
                self.factory.relist(lambda r: is_metadata_only(r.group, r.kind))

            threading.Thread(target=compact, name="kubepulse-compact", daemon=True).start()
        else:
            relisted = self.factory.relist()
            log.info("large-cluster mode off: %d informers relist", len(relisted))

    def drain_states(self) -> dict[str, tuple[bool, bool]]:
        """node -> (cordoned, upgrade window active), for the detectors' drain mask (blocking-safe:
        reads the cache only)."""
        states: dict[str, tuple[bool, bool]] = {}
        for node in self.cache.list_objects("nodes"):
            name = (node.get("metadata") or {}).get("name")
            if not isinstance(name, str):
                continue
            report = self.cache.get(NODE_REPORTS.name, f"{GROUP}/NodeReport//{name}")
            window = ((report or {}).get("status") or {}).get("upgradeWindow") or {}
            states[name] = (bool((node.get("spec") or {}).get("unschedulable")), window.get("active") is True)
        return states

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

    async def _availability_loop(self) -> None:
        """Check which catalogue series exist: at start-up, soon again until the data is there, then hourly
        (collection-stack skill)."""
        started = time.monotonic()
        while not self._stop.is_set():
            try:
                await asyncio.to_thread(self.series.refresh_availability)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop must survive anything but a stop
                log.warning("feature-availability check failed (%s)", exc.__class__.__name__)
            uptime = time.monotonic() - started
            if await self._sleep(next_availability_check(self.series.availability, uptime)):
                return

    async def _metrics_ping_loop(self) -> None:
        """Ping the metrics store in the background; `/readyz` only reads the last result.

        One ping at a time (this loop is the only caller), each bounded by `PING_TIMEOUT`, so a
        hanging store can neither block a probe nor pile up requests.
        """
        loop = asyncio.get_running_loop()
        while not self._stop.is_set():
            try:
                # Not bounded by wait_for: a second ping must never start while one is stuck.
                await loop.run_in_executor(self._health_executor, self.series.ping)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop must survive anything but a stop
                log.warning("metrics-store ping failed (%s)", exc.__class__.__name__)
            if await self._sleep(PING_INTERVAL):
                return

    # ------------------------------------------------------------ runtime settings overrides

    def _apply_settings(self, settings: Settings) -> None:
        """Take settings whose `live` keys changed (config.md "Runtime overrides"). Only the parts
        that read them per request or per job follow; `restart` keys never change here."""
        self.settings = settings
        self.remediations.reconfigure(settings)
        self.analyses.reconfigure(settings)
        self.pull_requests.reconfigure(settings)
        self.fixes.reconfigure(settings)

    async def reload_settings(self) -> bool:
        """Re-read the stored overrides and apply `live` changes; True when the settings changed."""
        stored = await asyncio.to_thread(self.store.settings_overrides)
        fresh = await asyncio.to_thread(self.overrides.refresh, stored)
        if fresh is None:
            return False
        self._apply_settings(fresh)
        log.info("runtime settings overrides applied")
        return True

    async def _settings_loop(self) -> None:
        """Every replica re-reads the overrides, so a PUT on another replica applies here too."""
        while not self._stop.is_set():
            try:
                async with self._settings_lock:
                    await self.reload_settings()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - the loop must survive anything but a stop
                log.warning("settings overrides could not be read (%s)", exc.__class__.__name__)
            if await self._sleep(SETTINGS_REFRESH_INTERVAL):
                return

    def api_key_file_present(self) -> bool:
        """Whether the provider API key file is mounted now (blocking: a stat)."""
        path = self.options.llm_api_key_file
        return path is not None and path.is_file()

    async def settings_view(self, *, writes_enabled: bool) -> dict[str, Any]:
        """`GET /settings` (api.md "Settings"): fresh from the store when it answers, else the
        last overrides this replica read."""
        try:
            async with self._settings_lock:
                await self.reload_settings()
        except Exception as exc:  # noqa: BLE001 - serve what this replica runs with
            log.warning("settings overrides could not be read (%s)", exc.__class__.__name__)
        return await asyncio.to_thread(self.overrides.view, writes_enabled=writes_enabled)

    async def update_settings(
        self,
        *,
        set_values: Mapping[str, Any],
        reset: list[str],
        actor: str,
        request_id: str | None,
        writes_enabled: bool = True,
    ) -> dict[str, Any]:
        """`PUT /settings`: validate, store with the audit action, apply `live` keys, announce.

        Raises `overrides.NotWritableError` or `overrides.OverrideError`; nothing is stored then."""
        async with self._settings_lock:
            stored = await asyncio.to_thread(self.store.settings_overrides)
            present = await asyncio.to_thread(self.api_key_file_present)
            values = {k: d.get("value") for k, d in stored.items()}
            await asyncio.to_thread(
                check_change, self.overrides.config, values, set_values, reset, key_file_present=present
            )
            after, changed = await asyncio.to_thread(
                lambda: self.store.save_settings_overrides(
                    set_values=set_values, reset=reset, actor=actor, request_id=request_id
                )
            )
            fresh = await asyncio.to_thread(self.overrides.refresh, after)
            if fresh is not None:
                self._apply_settings(fresh)
            if changed:
                pending = await asyncio.to_thread(self.overrides.pending_restart)
                self.publish("settings.changed", {"keys": changed, "pending_restart": pending})
        return await asyncio.to_thread(self.overrides.view, writes_enabled=writes_enabled)

    async def _snapshot_loop(self) -> None:
        interval = self.settings.core.snapshots.interval_minutes * 60.0
        if interval <= 0:
            return
        while True:
            if self.cache.synced():
                try:
                    await asyncio.to_thread(self.snapshotter.write, "scheduled")
                except Exception:
                    log.exception("scheduled snapshot failed")
                await asyncio.sleep(interval)
            else:
                await asyncio.sleep(2.0)

    async def _retention_loop(self) -> None:
        while True:
            await self.run_retention()
            await asyncio.sleep(RETENTION_INTERVAL)

    async def run_retention(self) -> None:
        """One pass of the daily retention job (security-privacy skill, "Retention")."""
        try:
            await self.remediations.sweep()  # jobs past their deadline whose replica is gone
        except Exception:
            log.exception("remediation sweep failed")
        try:
            await self.analyses.sweep()
        except Exception:
            log.exception("analysis sweep failed")
        if self.settings.audit.enabled:
            try:
                removed = await asyncio.to_thread(self.store.prune_audit, self.settings.audit.retention_days)
                if removed:
                    log.info("audit retention removed %d rows", removed)
            except Exception:
                log.exception("audit retention failed")
        if self.journal.enabled:
            try:
                removed = await asyncio.to_thread(self.journal.prune)
                if removed:
                    log.info("change retention removed %d records", removed)
            except Exception:
                log.exception("change retention failed")
        try:
            removed = await asyncio.to_thread(
                self.store.prune_detections, self.settings.intelligence.runtime.detection_retention_days
            )
            if removed:
                log.info("detection retention removed %d rows", removed)
        except Exception:
            log.exception("detection retention failed")
        try:
            removed = await asyncio.to_thread(
                self.store.prune_rollouts, self.settings.intelligence.runtime.detection_retention_days
            )
            if removed:
                log.info("rollout retention removed %d finished rollouts", removed)
        except Exception:
            log.exception("rollout retention failed")
        try:
            removed = await asyncio.to_thread(
                self.store.prune_incidents, self.settings.incidents.retention_days
            )
            if removed:
                log.info("incident retention removed %d resolved incidents", removed)
        except Exception:
            log.exception("incident retention failed")
        if not self.incidents.enabled:
            # Agent-problem findings an earlier run left open would stay open forever (data-formats §9).
            try:
                retired = await asyncio.to_thread(self.incidents.retire_agent_problems)
                if retired:
                    log.info("incidents disabled: resolved %d agent-problem findings", retired)
            except Exception as exc:  # noqa: BLE001 - tried again at the next pass
                log.warning("agent-problem findings could not be resolved (%s)", exc.__class__.__name__)
        try:
            removed = await asyncio.to_thread(self.events_store.prune)
            if removed:
                log.info("event retention removed %d rows", removed)
        except Exception:
            log.exception("event retention failed")
        # Provider calls are always recorded (AGENTS.md rule 16), so they are always pruned.
        try:
            calls, jobs = await asyncio.to_thread(self.remediations.prune, self.settings.audit.retention_days)
            if calls or jobs:
                log.info("remediation retention removed %d provider calls and %d jobs", calls, jobs)
        except Exception:
            log.exception("remediation retention failed")
        try:
            removed = await asyncio.to_thread(self.analyses.prune, self.settings.audit.retention_days)
            if removed:
                log.info("analysis retention removed %d finished analyses", removed)
        except Exception:
            log.exception("analysis retention failed")
        try:
            removed = await asyncio.to_thread(self.store.prune_fixes, self.settings.audit.retention_days)
            if removed:
                log.info("fix retention removed %d ended fixes", removed)
        except Exception:
            log.exception("fix retention failed")

    # ------------------------------------------------------------ queries used by the API

    async def readiness(self) -> Readiness:
        pending = self.cache.pending()
        own_pending = [i.name for i in self._own_informers() if not i.synced.is_set()]
        informers_ok = self.discovered.is_set() and self.cache.synced() and not own_pending
        try:
            # Under the probe's 3 s timeout, so a slow store answers 503 instead of a timed-out probe.
            store_ok = await self._health_call(self.store.ping, STORE_PING_TIMEOUT)
        except Exception:  # noqa: BLE001 - any store failure means not ready
            store_ok = False
        metrics_check = await self._metrics_store_check()
        checks: dict[str, Any] = {
            "informers": {
                "synced": informers_ok,
                "resources": len(self.cache.resources()),
                "pending": pending[:20] + own_pending,
            },
            "store": {"ok": store_ok},
            "metrics_store": metrics_check,
            "leader": self.is_leader,
        }
        loops = self.loop_health()
        checks["loops"] = loops
        checks["detectors"] = self.detections.report()
        checks["incidents"] = self.incidents.report()
        checks["events"] = self.events_store.report()
        checks["large_cluster"] = self.large_cluster.report()
        # The metrics store is reported but never gates readiness (api.md, decided 2026-12-15): a
        # metrics outage must not take the dashboard, findings and change history out of the Service.
        return Readiness(informers_ok and store_ok and not loops["stopped"], checks)

    async def _metrics_store_check(self) -> dict[str, Any]:
        """`checks.metrics_store` (api.md): the background ping's last result; it never gates
        readiness and never waits on the store."""
        if not self.series.configured:
            return {"ok": True, "checked": False, "configured": False}
        ping = self.series.last_ping()
        availability = self.series.availability
        return {
            "ok": ping.fresh_ok(),
            "checked": True,
            "configured": True,
            "missing": availability.missing(),
            "checked_at": availability.checked_at.strftime("%Y-%m-%dT%H:%M:%SZ")
            if availability.checked_at
            else None,
            "pinged_at": ping.at.strftime("%Y-%m-%dT%H:%M:%SZ") if ping.at else None,
            # How the last request reached the store (config.md, "Reaching the metrics store"); a
            # client given to core (tests) has no resolver and reports no mode.
            "address": self.store_address.report()
            if self.store_address is not None
            else {"mode": None, "stale_seconds": None},
        }

    def loop_health(self) -> dict[str, Any]:
        """Background loops that have stopped on their own (`stopped`, fails readiness) or that keep
        failing (`failing`, reported only: a broken API group must not take the replica out)."""
        stopped: list[str] = []
        failing: list[str] = []
        if not self._stop.is_set():
            stopped.extend(t.get_name() for t in [*self._tasks, *self._leader_tasks] if t.done())
            informers = [*self.factory.informers.values(), *self._own_informers()]
            stopped.extend(f"informer:{i.name}" for i in informers if not i.alive)
            failing.extend(f"informer:{i.name}" for i in informers if i.failures >= PERSISTENT_FAILURES)
            if self.elector is not None and self.elector.consecutive_errors >= PERSISTENT_ERRORS:
                failing.append("leader-election")
            # The Events store's informer while this replica leads, and its writer (`events`).
            events_stopped, events_failing = self.events_store.loop_problems()
            stopped.extend(events_stopped)
            failing.extend(events_failing)
        if self.discovery_failures >= PERSISTENT_DISCOVERY_FAILURES:
            failing.append("discovery")
        if self.detections.failing:
            failing.append("detections")
        if self.incidents.failing:
            failing.append("incidents")
        if self.fixes.failing:
            failing.append("fixes")
        return {"ok": not stopped, "stopped": sorted(stopped)[:20], "failing": sorted(failing)[:20]}

    def _matching_assessment(self, key: tuple[str, str, tuple[str, ...], bool]) -> str | None:
        """Name of the newest cached UpgradeAssessment (any author) that asks for the same thing."""
        best: tuple[str, str] | None = None
        for obj in self.cache.list_objects(UPGRADE_ASSESSMENTS.name):
            metadata = obj.get("metadata") or {}
            name = metadata.get("name")
            if not isinstance(name, str):
                continue
            try:
                parsed = parse_spec(obj.get("spec") or {})
            except SpecError:
                continue
            if assessment_key(parsed) != key:
                continue
            candidate = (str(metadata.get("creationTimestamp") or ""), name)
            if best is None or candidate > best:
                best = candidate
        return best[1] if best else None

    async def create_assessment(
        self, *, target_version: str, scope: str, namespaces: list[str], include_readiness: bool
    ) -> AssessmentRequest:
        """Rerun the UpgradeAssessment that matches this request, or create one when none does.

        Matching: same targetVersion, scope, sorted namespaces and includeReadiness. A rerun sets
        the rerun annotation, so the leader's controller analyses again under the same id and
        resolves findings that have disappeared (a new object per request would leave the older
        object's findings open forever). The id is the object's name.
        """
        if not self.cache.has_resource(UPGRADE_ASSESSMENTS.name):
            raise NotInstalledError("the UpgradeAssessment CRD is not installed in this cluster")
        stored_namespaces = sorted(namespaces) if scope == "namespaces" else []
        existing = self._matching_assessment(
            (target_version, scope, tuple(stored_namespaces), include_readiness)
        )
        if existing is not None:
            token = f"{utc_now()}-{secrets.token_hex(3)}"
            try:
                await asyncio.to_thread(
                    self.kube.request,
                    "PATCH",
                    UPGRADE_ASSESSMENTS.path(name=existing),
                    body={"metadata": {"annotations": {RERUN_ANNOTATION: token}}},
                    content_type="application/merge-patch+json",
                    timeout=10.0,
                )
            except KubeApiError as exc:
                if exc.status != 404:
                    raise
                existing = None  # deleted since the cache last saw it: create a new one
            else:
                await asyncio.to_thread(
                    self.store.ensure_assessment,
                    existing,
                    target_version=target_version,
                    scope=scope,
                    namespaces=stored_namespaces,
                    include_readiness=include_readiness,
                )
                return AssessmentRequest(existing, True)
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
        # The controller may already have written the row; never overwrite its phase.
        await asyncio.to_thread(
            self.store.ensure_assessment,
            name,
            target_version=target_version,
            scope=scope,
            namespaces=stored_namespaces,
            include_readiness=include_readiness,
        )
        return AssessmentRequest(name, False)


def default_identity(pod_name: str | None) -> str:
    """The leader-election identity: the pod name plus a random suffix (unique per process)."""
    return f"{pod_name or 'kubepulse-core'}-{secrets.token_hex(3)}"
