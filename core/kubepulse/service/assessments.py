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

The store row is written before the status patch, so a patch that fails (or a pod that dies between
the two writes) must be repaired: when the row is terminal and the object's status `phase` or
`observedGeneration` differs from it, `reconcile` patches the status again from the row. The patch
is idempotent. A Failed status nulls the fields of an earlier Completed run.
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
from kubepulse.kb.model import SEVERITIES, KBEntry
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
# Catch-up settle (crds.md, UpgradeAssessment): informers deliver objects applied together with the
# assessment over separate watches, so a run waits this long after first seeing its assessment.
SETTLE_SECONDS: Final = 2.0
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


def completed_status(
    *,
    snapshot_id: Any,
    current_version: Any,
    kb_version: Any,
    started: str,
    completed: str,
    generation: int,
    summary: Mapping[str, int],
    top: Sequence[Mapping[str, Any]],
    total: int,
    previous_conditions: Any,
) -> dict[str, Any]:
    """The status of a Completed run (crds.md). `top` holds findings with kb_id, severity and object."""
    return {
        "phase": "Completed",
        "observedGeneration": generation,
        "snapshotId": snapshot_id,
        "currentVersion": current_version,
        "kbVersion": kb_version,
        "startedAt": started,
        "completedAt": completed,
        "summary": dict(summary),
        "topFindings": [
            {
                "id": f["id"],
                "kbId": f["kb_id"],
                "severity": f["severity"],
                "object": object_label(f["object"]),
            }
            for f in top[:TOP_FINDINGS]
        ],
        "conditions": [
            condition(
                previous_conditions,
                status="True",
                reason="AnalysisComplete",
                message=f"{total} findings",
                now=completed,
                generation=generation,
            )
        ],
    }


def failed_status(
    *,
    generation: int,
    started: str,
    completed: str,
    reason: str,
    message: str,
    previous_conditions: Any,
) -> dict[str, Any]:
    """The status of a Failed run. Fields of an earlier Completed run are nulled (merge patch)."""
    return {
        "phase": "Failed",
        "observedGeneration": generation,
        "snapshotId": None,
        "currentVersion": None,
        "kbVersion": None,
        "summary": None,
        "topFindings": None,
        "startedAt": started,
        "completedAt": completed,
        "conditions": [
            condition(
                previous_conditions,
                status="False",
                reason=reason,
                message=message,
                now=completed,
                generation=generation,
            )
        ],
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


def _analyze_document(
    snapshot: Snapshot,
    entries: Sequence[KBEntry],
    *,
    namespaces: list[str] | None,
    target: str,
    include_readiness: bool,
    kb_version: str,
) -> dict[str, Any]:
    """Scope, analyse and serialise in one blocking call (run with `asyncio.to_thread`)."""
    if namespaces is not None:
        snapshot = scope_snapshot(snapshot, namespaces)
    result = analyze(
        snapshot, entries, target=target, include_readiness=include_readiness, kb_version=kb_version
    )
    document: dict[str, Any] = result.to_dict()
    return document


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
        settle_seconds: float = SETTLE_SECONDS,
    ) -> None:
        self.settle_seconds = settle_seconds
        # name -> (run token, monotonic time the cache first delivered it); loop-thread only.
        self._seen: dict[str, tuple[tuple[Any, Any, Any], float]] = {}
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
        # (phase, observedGeneration) of the last terminal status this process patched successfully,
        # per assessment: the cached object lags its own patch, and must not trigger a second one.
        self._written: dict[str, tuple[str, int]] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------ queue

    def on_cache_event(self, event: CacheEvent) -> None:
        """Cache listener (informer thread): enqueue UpgradeAssessment names."""
        if event.resource != UPGRADE_ASSESSMENTS.name or self._loop is None:
            return
        name = (event.obj.get("metadata") or {}).get("name")
        if isinstance(name, str):
            self._loop.call_soon_threadsafe(self._notice, name, event.obj, event.type == "DELETED")

    def _notice(self, name: str, obj: Mapping[str, Any], deleted: bool) -> None:
        """Loop thread: remember when this run's object first reached the cache, then enqueue."""
        if deleted:
            self._seen.pop(name, None)
        else:
            token = self._token(obj)
            if name not in self._seen or self._seen[name][0] != token:
                self._seen[name] = (token, time.monotonic())
        self.enqueue(name)

    @staticmethod
    def _token(obj: Mapping[str, Any]) -> tuple[Any, Any, Any]:
        metadata = obj.get("metadata") or {}
        return (
            metadata.get("uid"),
            metadata.get("generation"),
            (metadata.get("annotations") or {}).get(RERUN_ANNOTATION),
        )

    async def _settle(self, name: str, obj: Mapping[str, Any]) -> None:
        """Wait out the catch-up settle (bounded, on the loop) so informers deliver sibling objects."""
        seen = self._seen.get(name)
        if seen is None or seen[0] != self._token(obj):
            seen = (self._token(obj), time.monotonic())
            self._seen[name] = seen
        remaining = seen[1] + self.settle_seconds - time.monotonic()
        if remaining > 0:
            await asyncio.sleep(min(remaining, self.settle_seconds))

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
            if row is not None and await self._repair_status(name, obj, row):
                return "repaired"
            return "noop"
        if not self.cache.synced():
            self._requeue_later(name, self.not_synced_delay)
            return "waiting"
        await self._run(name, obj, row)
        return "ran"

    async def _repair_status(self, name: str, obj: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
        """Patch the CR status from the store row when a terminal status never reached the object."""
        phase = row.get("phase")
        generation = row.get("observed_generation")
        if phase not in ("Completed", "Failed") or generation is None:
            return False
        if self._written.get(name) == (phase, int(generation)):
            return False
        status = obj.get("status") or {}
        if (
            status.get("phase") == phase
            and status.get("observedGeneration") == generation
            and status.get("completedAt") == row.get("completed_at")
        ):
            self._written[name] = (str(phase), int(generation))
            return False
        previous = status.get("conditions")
        now = self.clock()
        if phase == "Completed":
            top: list[dict[str, Any]] = []
            for finding_id in list(row.get("finding_ids") or [])[:TOP_FINDINGS]:
                found = await asyncio.to_thread(self.store.get_finding, str(finding_id))
                if found is not None:
                    top.append(found)
            patch = completed_status(
                snapshot_id=row.get("snapshot_id"),
                current_version=row.get("current_version"),
                kb_version=row.get("kb_version"),
                started=row.get("started_at") or now,
                completed=row.get("completed_at") or now,
                generation=int(generation),
                summary=row.get("summary") or summarize([]),
                top=top,
                total=len(row.get("finding_ids") or []),
                previous_conditions=previous,
            )
        else:
            try:
                parse_spec(obj.get("spec") or {})
                reason = "InvalidInput"
            except SpecError as exc:
                reason = exc.reason
            patch = failed_status(
                generation=int(generation),
                started=row.get("started_at") or now,
                completed=row.get("completed_at") or now,
                reason=reason,
                message=str(row.get("message") or ""),
                previous_conditions=previous,
            )
        await self._patch_status(name, patch)
        self._written[name] = (str(phase), int(generation))
        log.info("assessment %s: status repaired from the store (%s)", name, phase)
        return True

    async def _run(self, name: str, obj: Mapping[str, Any], row: Mapping[str, Any] | None) -> None:
        metadata = obj.get("metadata") or {}
        generation = int(metadata.get("generation") or 0)
        rerun = (metadata.get("annotations") or {}).get(RERUN_ANNOTATION)
        previous_conditions = (obj.get("status") or {}).get("conditions")
        self._written.pop(name, None)  # a new run: the earlier terminal status no longer counts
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

        await self._settle(name, obj)
        snapshot = await asyncio.to_thread(self.snapshotter.take, "assessment")
        kb = self.kb()
        try:
            # Scoping, analysis and serialisation are CPU work over the whole snapshot: one thread.
            document = await asyncio.to_thread(
                _analyze_document,
                snapshot,
                kb.entries,
                namespaces=parsed["namespaces"] if parsed["scope"] == "namespaces" else None,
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
        patch_error: Exception | None = None
        try:
            await self._patch_status(
                name,
                completed_status(
                    snapshot_id=snapshot.id,
                    current_version=document["current_version"],
                    kb_version=document["kb_version"],
                    started=started,
                    completed=completed,
                    generation=generation,
                    summary=summary,
                    top=findings[:TOP_FINDINGS],
                    total=len(findings),
                    previous_conditions=previous_conditions,
                ),
            )
            self._written[name] = ("Completed", generation)
        except Exception as exc:  # noqa: BLE001 - announce the run first, then let the requeue repair it
            patch_error = exc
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
        if patch_error is not None:
            # The row is terminal, so the requeued reconcile re-patches the status (`_repair_status`).
            raise patch_error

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
            snapshot_id=None,
            current_version=None,
            kb_version=None,
            summary={},
            coverage=None,
            errors=[],
        )
        patch_error: Exception | None = None
        try:
            await self._patch_status(
                name,
                failed_status(
                    generation=generation,
                    started=started,
                    completed=now,
                    reason=reason,
                    message=message,
                    previous_conditions=previous_conditions,
                ),
            )
            self._written[name] = ("Failed", generation)
        except Exception as exc:  # noqa: BLE001 - announce first, repair on the requeue
            patch_error = exc
        self.publish("assessment.updated", {"id": name, "phase": "Failed", "reason": reason})
        if patch_error is not None:
            raise patch_error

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
