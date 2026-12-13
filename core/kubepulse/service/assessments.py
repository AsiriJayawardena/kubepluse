"""The UpgradeAssessment controller (docs/specs/crds.md; core-service skill, "Controllers").

Leader only. It orchestrates library calls and holds no analysis logic of its own:

    cache snapshot -> prechange.analyzer.analyze (in a thread) -> store.record_run -> CR status + SSE

Triggers: a new object, a spec change (`metadata.generation` differs from
`status.observedGeneration`), a new value of the `kubepulse.example.io/rerun` annotation, an
interrupted run (`phase` Pending or Running), or a store that has no row for the object yet.
Reconciles are serialised and idempotent: a reconcile that finds nothing to do changes nothing, so
the controller's own status writes do not loop.

`spec.scope: namespaces` keeps cluster-scoped objects plus namespaced objects in `spec.namespaces`
(as the CRD describes). A non-empty `spec.kbRef` fails the run with reason `KBRefUnsupported`
until KB sources other than the bundled one land (config.md `intelligence.preChange.kb`).

Status is written through the status subresource with a JSON merge patch, which cannot conflict;
transient API errors are retried by the client, and a failed reconcile is requeued with backoff.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import re
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Final

from kubepulse.kb.loader import KnowledgeBase
from kubepulse.kb.model import SEVERITIES
from kubepulse.prechange.analyzer import AnalysisInputError, analyze
from kubepulse.service.cache import CacheEvent, ClusterCache
from kubepulse.service.crds import GROUP, RERUN_ANNOTATION, UPGRADE_ASSESSMENTS
from kubepulse.service.kube import KubeApiError, KubeClient
from kubepulse.service.metrics import RECONCILE_SECONDS, RECONCILE_TOTAL
from kubepulse.service.snapshots import Snapshotter
from kubepulse.snapshot.formats import utc_now
from kubepulse.snapshot.model import Snapshot
from kubepulse.store.repo import Store

log = logging.getLogger(__name__)

CONTROLLER: Final = "upgradeassessment"
TOP_FINDINGS: Final = 20
TARGET_RE: Final = re.compile(r"^1\.[0-9]{1,2}$")
REQUEUE_NOT_SYNCED: Final = 2.0
REQUEUE_ERROR_MAX: Final = 60.0

Publish = Callable[[str, Mapping[str, Any]], None]


def object_key(name: str) -> str:
    return f"{GROUP}/UpgradeAssessment//{name}"


def object_label(obj: Mapping[str, Any]) -> str:
    """`Kind/name` or `Kind/namespace/name` (crds.md topFindings.object)."""
    namespace = obj.get("namespace")
    return (
        f"{obj.get('kind')}/{namespace}/{obj.get('name')}"
        if namespace
        else f"{obj.get('kind')}/{obj.get('name')}"
    )


def summarize(findings: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = dict.fromkeys(reversed(SEVERITIES), 0)
    for finding in findings:
        counts[str(finding["severity"])] += 1
    return counts


def condition(
    previous: Any, *, status: str, reason: str, message: str, now: str, generation: int
) -> dict[str, Any]:
    """The `Ready` condition; `lastTransitionTime` moves only when the status changes."""
    last = now
    for cond in previous if isinstance(previous, list) else []:
        if isinstance(cond, Mapping) and cond.get("type") == "Ready" and cond.get("status") == status:
            last = str(cond.get("lastTransitionTime") or now)
    return {
        "type": "Ready",
        "status": status,
        "reason": reason,
        "message": message[:1024],
        "lastTransitionTime": last,
        "observedGeneration": generation,
    }


def scope_snapshot(snapshot: Snapshot, namespaces: list[str]) -> Snapshot:
    """Cluster-scoped objects plus namespaced objects in `namespaces` (meta and id unchanged)."""
    wanted = set(namespaces)
    kept = tuple(
        obj
        for obj in snapshot.objects
        if not (obj.get("metadata") or {}).get("namespace")
        or (obj.get("metadata") or {}).get("namespace") in wanted
    )
    return dataclasses.replace(snapshot, objects=kept)


class SpecError(ValueError):
    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def parse_spec(spec: Mapping[str, Any]) -> dict[str, Any]:
    target = spec.get("targetVersion")
    if not isinstance(target, str) or not TARGET_RE.match(target):
        raise SpecError("InvalidSpec", 'spec.targetVersion must look like "1.24"')
    scope = spec.get("scope") or "cluster"
    if scope not in ("cluster", "namespaces"):
        raise SpecError("InvalidSpec", "spec.scope must be cluster or namespaces")
    namespaces = [n for n in spec.get("namespaces") or [] if isinstance(n, str) and n]
    if scope == "namespaces" and not namespaces:
        raise SpecError("InvalidSpec", "spec.namespaces is required when spec.scope is namespaces")
    if spec.get("kbRef"):
        raise SpecError(
            "KBRefUnsupported", "spec.kbRef is not supported yet; leave it empty to use the bundled KB"
        )
    include = spec.get("includeReadiness")
    return {
        "target_version": target,
        "scope": scope,
        "namespaces": namespaces if scope == "namespaces" else [],
        "include_readiness": True if include is None else bool(include),
    }


class AssessmentController:
    def __init__(
        self,
        *,
        cache: ClusterCache,
        store: Store,
        kube: KubeClient,
        kb: Callable[[], KnowledgeBase],
        snapshotter: Snapshotter,
        publish: Publish,
        clock: Callable[[], str] = utc_now,
        not_synced_delay: float = REQUEUE_NOT_SYNCED,
    ) -> None:
        self.cache = cache
        self.store = store
        self.kube = kube
        self.kb = kb
        self.snapshotter = snapshotter
        self.publish = publish
        self.clock = clock
        self.not_synced_delay = not_synced_delay
        self._queue: asyncio.Queue[str] | None = None
        self._pending: set[str] = set()
        self._failures: dict[str, int] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------ queue

    def on_cache_event(self, event: CacheEvent) -> None:
        """Cache listener (informer thread): enqueue UpgradeAssessment names."""
        if event.resource != UPGRADE_ASSESSMENTS.name or self._loop is None:
            return
        name = (event.obj.get("metadata") or {}).get("name")
        if isinstance(name, str):
            self._loop.call_soon_threadsafe(self.enqueue, name)

    def enqueue(self, name: str) -> None:
        if self._queue is None or name in self._pending:
            return
        self._pending.add(name)
        self._queue.put_nowait(name)

    def _requeue_later(self, name: str, delay: float) -> None:
        if self._loop is not None:
            self._loop.call_later(delay, self.enqueue, name)

    async def run(self) -> None:
        """Process the queue until cancelled (leadership lost or shutdown)."""
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue()
        self._pending.clear()
        self.cache.add_listener(self.on_cache_event)
        try:
            for obj in self.cache.list_objects(UPGRADE_ASSESSMENTS.name):
                name = (obj.get("metadata") or {}).get("name")
                if isinstance(name, str):
                    self.enqueue(name)
            while True:
                name = await self._queue.get()
                self._pending.discard(name)
                started = time.monotonic()
                result = "error"
                try:
                    result = await self.reconcile(name)
                    self._failures.pop(name, None)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    failures = self._failures.get(name, 0) + 1
                    self._failures[name] = failures
                    delay = min(REQUEUE_ERROR_MAX, 2.0**failures)
                    log.exception("reconcile %s failed; retrying in %.0fs", name, delay)
                    self._requeue_later(name, delay)
                finally:
                    RECONCILE_SECONDS.labels(controller=CONTROLLER).observe(time.monotonic() - started)
                    RECONCILE_TOTAL.labels(controller=CONTROLLER, result=result).inc()
        finally:
            self.cache.remove_listener(self.on_cache_event)
            self._loop = None
            self._queue = None

    # ------------------------------------------------------------ reconcile

    @staticmethod
    def _needs_run(obj: Mapping[str, Any], row: Mapping[str, Any] | None) -> bool:
        """Decided from the store row, which the controller writes before the status: the cached
        object may still carry an older status (our own patch not watched back yet), and trusting it
        would start the same run again."""
        metadata = obj.get("metadata") or {}
        generation = int(metadata.get("generation") or 0)
        rerun = (metadata.get("annotations") or {}).get(RERUN_ANNOTATION)
        if row is None or row.get("observed_generation") != generation:
            return True
        if row.get("phase") not in ("Completed", "Failed"):
            return True  # Pending (created through the API) or Running (interrupted)
        return bool(rerun) and rerun != row.get("rerun_token")

    async def reconcile(self, name: str) -> str:
        obj = self.cache.get(UPGRADE_ASSESSMENTS.name, object_key(name))
        if obj is None:
            return "deleted"
        metadata = obj.get("metadata") or {}
        uid = metadata.get("uid")
        row = await asyncio.to_thread(self.store.get_assessment_row, name)
        if row is not None and uid and row.get("uid") and row["uid"] != uid:
            row = None  # deleted and re-created under the same name
        if not self._needs_run(obj, row):
            return "noop"
        if not self.cache.synced():
            self._requeue_later(name, self.not_synced_delay)
            return "waiting"
        await self._run(name, obj, row)
        return "ran"

    async def _run(self, name: str, obj: Mapping[str, Any], row: Mapping[str, Any] | None) -> None:
        metadata = obj.get("metadata") or {}
        generation = int(metadata.get("generation") or 0)
        rerun = (metadata.get("annotations") or {}).get(RERUN_ANNOTATION)
        previous_conditions = (obj.get("status") or {}).get("conditions")
        started = self.clock()
        runs = int(row["runs"]) + 1 if row else 1
        spec = obj.get("spec") or {}
        try:
            parsed = parse_spec(spec)
        except SpecError as exc:
            await self._fail(
                name,
                uid=metadata.get("uid"),
                generation=generation,
                rerun=rerun,
                runs=runs,
                started=started,
                reason=exc.reason,
                message=str(exc),
                previous_conditions=previous_conditions,
                target=str(spec.get("targetVersion") or ""),
            )
            return

        await asyncio.to_thread(
            self.store.upsert_assessment,
            name,
            uid=metadata.get("uid"),
            generation=generation,
            phase="Running",
            started_at=started,
            completed_at=None,
            message=None,
            rerun_token=rerun,
            **parsed,
        )
        await self._patch_status(
            name,
            {
                "phase": "Running",
                "observedGeneration": generation,
                "startedAt": started,
                "conditions": [
                    condition(
                        previous_conditions,
                        status="False",
                        reason="Running",
                        message="analysis running",
                        now=started,
                        generation=generation,
                    )
                ],
            },
        )
        self.publish("assessment.updated", {"id": name, "phase": "Running"})

        snapshot = await asyncio.to_thread(self.snapshotter.take, "assessment")
        if parsed["scope"] == "namespaces":
            snapshot = scope_snapshot(snapshot, parsed["namespaces"])
        kb = self.kb()
        try:
            result = await asyncio.to_thread(
                analyze,
                snapshot,
                kb.entries,
                target=parsed["target_version"],
                include_readiness=parsed["include_readiness"],
                kb_version=kb.version,
            )
        except AnalysisInputError as exc:
            await self._fail(
                name,
                uid=metadata.get("uid"),
                generation=generation,
                rerun=rerun,
                runs=runs,
                started=started,
                reason="InvalidInput",
                message=str(exc),
                previous_conditions=previous_conditions,
                target=parsed["target_version"],
            )
            return
        document = result.to_dict()
        findings: list[dict[str, Any]] = document["findings"]
        outcome = await asyncio.to_thread(self.store.record_run, name, findings)
        summary = summarize(findings)
        completed = self.clock()
        await asyncio.to_thread(
            self.store.upsert_assessment,
            name,
            phase="Completed",
            observed_generation=generation,
            runs=runs,
            snapshot_id=snapshot.id,
            current_version=document["current_version"],
            kb_version=document["kb_version"],
            summary=summary,
            coverage=document["coverage"],
            errors=document["errors"],
            finding_ids=[f["id"] for f in findings],
            completed_at=completed,
            message=None,
        )
        await self._patch_status(
            name,
            {
                "phase": "Completed",
                "observedGeneration": generation,
                "snapshotId": snapshot.id,
                "currentVersion": document["current_version"],
                "kbVersion": document["kb_version"],
                "startedAt": started,
                "completedAt": completed,
                "summary": summary,
                "topFindings": [
                    {
                        "id": f["id"],
                        "kbId": f["kb_id"],
                        "severity": f["severity"],
                        "object": object_label(f["object"]),
                    }
                    for f in findings[:TOP_FINDINGS]
                ],
                "conditions": [
                    condition(
                        previous_conditions,
                        status="True",
                        reason="AnalysisComplete",
                        message=f"{len(findings)} findings",
                        now=completed,
                        generation=generation,
                    )
                ],
            },
        )
        for finding in [*outcome.created, *outcome.reopened]:
            self.publish(
                "finding.created",
                {
                    "id": finding["id"],
                    "kb_id": finding["kb_id"],
                    "severity": finding["severity"],
                    "object": finding["object"],
                    "assessment_id": name,
                },
            )
        for finding in outcome.resolved:
            self.publish(
                "finding.resolved", {"id": finding["id"], "kb_id": finding["kb_id"], "assessment_id": name}
            )
        self.publish("assessment.updated", {"id": name, "phase": "Completed", "summary": summary})

    async def _fail(
        self,
        name: str,
        *,
        uid: Any,
        generation: int,
        rerun: Any,
        runs: int,
        started: str,
        reason: str,
        message: str,
        previous_conditions: Any,
        target: str,
    ) -> None:
        now = self.clock()
        await asyncio.to_thread(
            self.store.upsert_assessment,
            name,
            uid=uid,
            target_version=target,
            generation=generation,
            observed_generation=generation,
            rerun_token=rerun,
            runs=runs,
            phase="Failed",
            started_at=started,
            completed_at=now,
            message=message,
        )
        await self._patch_status(
            name,
            {
                "phase": "Failed",
                "observedGeneration": generation,
                "startedAt": started,
                "completedAt": now,
                "conditions": [
                    condition(
                        previous_conditions,
                        status="False",
                        reason=reason,
                        message=message,
                        now=now,
                        generation=generation,
                    )
                ],
            },
        )
        self.publish("assessment.updated", {"id": name, "phase": "Failed", "reason": reason})

    async def _patch_status(self, name: str, status: Mapping[str, Any]) -> None:
        path = UPGRADE_ASSESSMENTS.path(name=name) + "/status"
        try:
            await asyncio.to_thread(
                self.kube.request,
                "PATCH",
                path,
                body={"status": dict(status)},
                content_type="application/merge-patch+json",
                timeout=10.0,
            )
        except KubeApiError as exc:
            if exc.status == 404:
                log.info("assessment %s was deleted during the run", name)
                return
            raise
