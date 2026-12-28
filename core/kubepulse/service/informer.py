"""Informers: list, then watch with bookmarks, one thread per resource (core-service skill).

The official client is synchronous, and a watch blocks on its socket, so each informer runs on its
own daemon thread and hands results to a sink (the `ClusterCache`, or the heartbeat tracker for
agent Leases). The asyncio side never blocks on the API server.

Loop per resource:
1. List in pages of 500 (`limit`/`continue`). An expired continue token (410) restarts the list.
2. Watch from the list's resourceVersion with `allowWatchBookmarks=true` and a server-side timeout.
   A normal end re-watches from the last resourceVersion seen (bookmarks included).
3. `410 Gone` (as an HTTP status or a watch ERROR event) relists at once. Other errors relist after
   a backoff with jitter.
4. `403`, `404` and `405` on list mark the resource as failed with the short reason testbed/snapshot.py
   uses (`forbidden`, `not found`, `not listable`); it then counts as done for readiness, appears as a
   snapshot warning, and is retried after `retry_failed_seconds` (RBAC may change). Three failed
   lists in a row before the first sync also mark it failed, so one broken API group cannot hold
   readiness forever; the informer keeps retrying.
5. Any other exception (a transport error that escaped the client, a bug in a sink) is logged by
   class name only, counted, and retried with the same backoff; the loop never dies. `failures`
   and `alive` feed `/readyz`, `failing_since` the `behind` of the cluster map.
6. `relist()` (another thread) ends the watch and lists again at once, with no failure counted:
   core's large-cluster mode switching (config.md). With `metadata_only` true at the start of a
   list or watch, the request asks for `PartialObjectMetadata` (data-formats §1, "Large-cluster
   mode"); the cache gives such objects their resource's kind.
"""

from __future__ import annotations

import functools
import logging
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any, Final, Protocol

from kubepulse.service.discovery import ApiResource, discover
from kubepulse.service.kube import KubeApiError, KubeClient, RetryPolicy, WatchStream
from kubepulse.service.metrics import INFORMER_COUNT, INFORMER_RELISTS, INFORMER_SYNCED
from kubepulse.service.trim import ACCEPT_METADATA_LIST, ACCEPT_METADATA_WATCH

log = logging.getLogger(__name__)

PAGE_SIZE: Final = 500
WATCH_TIMEOUT_SECONDS: Final = 290
LIST_TIMEOUT_SECONDS: Final = 60.0
FAILED_LISTS_BEFORE_WARNING: Final = 3
# Consecutive failed rounds after which /readyz lists the informer as failing.
PERSISTENT_FAILURES: Final = 5


class GoneError(Exception):
    """The resourceVersion is too old (HTTP 410): relist."""


class ReplaceStage(Protocol):
    """A list in progress: pages are reduced as they arrive; `commit` swaps the result in."""

    def add_page(self, raw_objects: Iterable[Mapping[str, Any]]) -> None: ...

    def commit(self) -> None: ...


class InformerSink(Protocol):
    def begin_replace(self, name: str) -> ReplaceStage: ...

    def replace(self, name: str, raw_objects: Iterable[Mapping[str, Any]]) -> None: ...

    def apply(self, name: str, event_type: str, raw: Mapping[str, Any]) -> None: ...

    def mark_failed(self, name: str, reason: str) -> None: ...


def classify(exc: KubeApiError) -> str:
    """Short, content-free reason, in the words testbed/snapshot.py uses for the same failures."""
    if exc.status == 403:
        return "forbidden"
    if exc.status == 405:
        return "not listable"
    if exc.status == 404:
        return "not found"
    if exc.status in (408, 504) or "timeout" in exc.reason.lower():
        return "timeout"
    if exc.status == 0:
        return "unreachable"
    return f"failed (HTTP {exc.status})"


def _resource_version(doc: Mapping[str, Any]) -> str:
    metadata = doc.get("metadata")
    rv = metadata.get("resourceVersion") if isinstance(metadata, Mapping) else None
    return rv if isinstance(rv, str) else ""


class Informer:
    """List and watch one resource (optionally in one namespace) into a sink."""

    def __init__(
        self,
        client: KubeClient,
        resource: ApiResource,
        sink: InformerSink,
        *,
        name: str | None = None,
        namespace: str | None = None,
        page_size: int = PAGE_SIZE,
        watch_timeout: int = WATCH_TIMEOUT_SECONDS,
        backoff: RetryPolicy | None = None,
        retry_failed_seconds: float = 600.0,
        metadata_only: Callable[[], bool] | None = None,
    ) -> None:
        self.client = client
        self.resource = resource
        self.sink = sink
        self.name = name or resource.name
        self.namespace = namespace
        self.page_size = page_size
        self.watch_timeout = watch_timeout
        self.backoff = backoff or RetryPolicy(attempts=1_000_000, base_seconds=1.0, max_seconds=30.0)
        self.retry_failed_seconds = retry_failed_seconds
        self._stop = threading.Event()
        self._stream: WatchStream | None = None
        self._stream_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.synced = threading.Event()
        self.failures = 0  # consecutive failed rounds; reset by a successful list
        self.failing_since: float | None = None  # the first failure since the last list that worked
        self._metadata_only = metadata_only
        self._relist = threading.Event()

    @property
    def path(self) -> str:
        return self.resource.path(namespace=self.namespace)

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self.run, name=f"informer-{self.name}", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._stream_lock:
            stream = self._stream
        if stream is not None:
            stream.close()

    def relist(self) -> None:
        """End the current watch and list again at once (from any thread)."""
        self._relist.set()
        with self._stream_lock:
            stream = self._stream
        if stream is not None:
            stream.close()

    def _metadata(self) -> bool:
        return self._metadata_only is not None and self._metadata_only()

    def _get_page(self, query: Mapping[str, str]) -> Any:
        # `accept` is passed only for a metadata-only list, so clients without it keep working.
        if self._metadata():
            return self.client.request(
                "GET", self.path, query=query, timeout=LIST_TIMEOUT_SECONDS, accept=ACCEPT_METADATA_LIST
            )
        return self.client.request("GET", self.path, query=query, timeout=LIST_TIMEOUT_SECONDS)

    def _open_watch(self, query: Mapping[str, str]) -> WatchStream:
        timeout = self.watch_timeout + 30
        if self._metadata():
            return self.client.watch(self.path, query=query, timeout=timeout, accept=ACCEPT_METADATA_WATCH)
        return self.client.watch(self.path, query=query, timeout=timeout)

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    @property
    def stopped(self) -> bool:
        return self._stop.is_set()

    @property
    def alive(self) -> bool:
        """False when the loop's thread ended although nobody stopped the informer."""
        return self._thread is None or self._thread.is_alive() or self._stop.is_set()

    # ------------------------------------------------------------ loop

    def run(self) -> None:
        failures = 0
        while not self._stop.is_set():
            try:
                self._relist.clear()
                rv = self._list()
                failures = 0
                self.failures = 0
                self.failing_since = None
                self._mark_synced()
                while not self._stop.is_set() and not self._relist.is_set():
                    rv = self._watch(rv)
                if self._relist.is_set():
                    INFORMER_RELISTS.labels(resource=self.name, reason="requested").inc()
            except GoneError:
                INFORMER_RELISTS.labels(resource=self.name, reason="gone").inc()
                continue
            except KubeApiError as exc:
                if self._stop.is_set():
                    return
                if self._relist.is_set():
                    continue  # the watch was closed for a requested relist
                self._fails()
                reason = classify(exc)
                if exc.status in (403, 404, 405):
                    log.warning(
                        "informer %s: list %s; retrying in %.0fs",
                        self.name,
                        reason,
                        self.retry_failed_seconds,
                    )
                    self.sink.mark_failed(self.name, reason)
                    self._mark_synced()
                    self._stop.wait(self.retry_failed_seconds)
                    continue
                failures += 1
                self.failures = failures
                if failures >= FAILED_LISTS_BEFORE_WARNING and not self.synced.is_set():
                    self.sink.mark_failed(self.name, reason)
                    self._mark_synced()
                INFORMER_RELISTS.labels(resource=self.name, reason="error").inc()
                delay = self.backoff.delay(min(failures, 6))
                log.info("informer %s: %s; relisting in %.1fs", self.name, reason, delay)
                self._stop.wait(delay)
            except Exception as exc:  # noqa: BLE001 - the loop must survive anything but a stop
                if self._stop.is_set():
                    return
                if self._relist.is_set():
                    continue  # the watch was closed for a requested relist
                self._fails()
                failures += 1
                self.failures = failures
                INFORMER_RELISTS.labels(resource=self.name, reason="exception").inc()
                delay = self.backoff.delay(min(failures, 6))
                # The class only: messages can carry object content.
                log.warning(
                    "informer %s: unexpected %s; relisting in %.1fs", self.name, exc.__class__.__name__, delay
                )
                self._stop.wait(delay)

    def _fails(self) -> None:
        if self.failing_since is None:
            self.failing_since = time.time()

    def _mark_synced(self) -> None:
        if not self.synced.is_set():
            self.synced.set()
            INFORMER_SYNCED.labels(resource=self.name).set(1)

    def _list(self) -> str:
        """List in pages. Each page is reduced into a staging map as it arrives, so the raw pages
        are never all held at once; the sink swaps the staged objects in when the list is complete."""
        stage = self.sink.begin_replace(self.name)
        continue_token = ""
        while True:
            query = {"limit": str(self.page_size)}
            if continue_token:
                query["continue"] = continue_token
            try:
                doc = self._get_page(query)
            except KubeApiError as exc:
                if exc.status == 410 and continue_token:
                    # continue token expired: start over with a fresh stage
                    stage = self.sink.begin_replace(self.name)
                    continue_token = ""
                    continue
                raise
            if self._stop.is_set():
                raise KubeApiError(0, "stopped")
            page = doc.get("items") if isinstance(doc, Mapping) else None
            stage.add_page(i for i in page or [] if isinstance(i, Mapping))
            metadata = doc.get("metadata") if isinstance(doc, Mapping) else None
            token = metadata.get("continue") if isinstance(metadata, Mapping) else None
            if not token:
                stage.commit()
                return _resource_version(doc) if isinstance(doc, Mapping) else ""
            continue_token = str(token)

    def _watch(self, rv: str) -> str:
        query = {"allowWatchBookmarks": "true", "timeoutSeconds": str(self.watch_timeout)}
        if rv:
            query["resourceVersion"] = rv
        try:
            stream = self._open_watch(query)
        except KubeApiError as exc:
            if exc.status == 410:
                raise GoneError from None
            raise
        with self._stream_lock:
            self._stream = stream
        try:
            if self._stop.is_set():
                return rv
            for event in stream:
                if self._stop.is_set() or self._relist.is_set():
                    break
                event_type = event.get("type")
                obj = event.get("object")
                if not isinstance(obj, Mapping):
                    continue
                if event_type == "ERROR":
                    code = obj.get("code")
                    if code == 410:
                        raise GoneError
                    reason = obj.get("reason")
                    raise KubeApiError(
                        int(code) if isinstance(code, int) else 0, str(reason or "watch error")
                    )
                new_rv = _resource_version(obj)
                if event_type == "BOOKMARK":
                    rv = new_rv or rv
                    continue
                if event_type in ("ADDED", "MODIFIED", "DELETED"):
                    self.sink.apply(self.name, str(event_type), obj)
                    rv = new_rv or rv
        finally:
            with self._stream_lock:
                self._stream = None
            stream.close()
        return rv


class InformerFactory:
    """Discovery-driven informers for every watchable resource that is not excluded.

    `requested` records every resource the factory ever started an informer for, so tests can
    assert that Secrets and the other excluded resources are never requested.
    """

    def __init__(
        self,
        client: KubeClient,
        sink: InformerSink,
        *,
        excluded: Iterable[str] = (),
        register: Callable[[ApiResource], None] | None = None,
        unregister: Callable[[str], None] | None = None,
        informer_kwargs: Mapping[str, Any] | None = None,
        metadata_only: Callable[[ApiResource], bool] | None = None,
    ) -> None:
        """`metadata_only(resource)`, asked at the start of each list and watch, says whether to
        request `PartialObjectMetadata` for it (core: large-cluster mode and `service.trim`)."""
        self.client = client
        self.sink = sink
        self.excluded = frozenset(excluded)
        self._register = register
        self._unregister = unregister
        self._informer_kwargs = dict(informer_kwargs or {})
        self._metadata_only = metadata_only
        self.informers: dict[str, Informer] = {}
        self.requested: list[ApiResource] = []
        self.warnings: list[str] = []
        self._lock = threading.Lock()

    def refresh(self) -> tuple[list[str], list[str]]:
        """Run discovery; start informers for new resources and stop vanished ones. Blocking.

        An informer is stopped only when discovery positively no longer lists its resource. When the
        resource list of the informer's group version could not be read (a flaky aggregated API), the
        informer stays: stopping it would drop its objects without DELETE records and re-baseline
        them (losing changes) on the next successful discovery.
        """
        result = discover(self.client, self.excluded)
        wanted = {r.name: r for r in result.resources}
        started: list[str] = []
        stopped: list[str] = []
        with self._lock:
            self.warnings = list(result.warnings)
            for name, informer in list(self.informers.items()):
                if name not in wanted or wanted[name].version != informer.resource.version:
                    if (informer.resource.group, informer.resource.version) in result.failed:
                        continue
                    informer.stop()
                    del self.informers[name]
                    if self._unregister is not None:
                        self._unregister(name)
                    stopped.append(name)
            for name, resource in wanted.items():
                if name in self.informers:
                    continue
                if self._register is not None:
                    self._register(resource)
                kwargs = dict(self._informer_kwargs)
                if self._metadata_only is not None:
                    kwargs["metadata_only"] = functools.partial(self._metadata_only, resource)
                informer = Informer(self.client, resource, self.sink, **kwargs)
                self.informers[name] = informer
                self.requested.append(resource)
                informer.start()
                started.append(name)
            INFORMER_COUNT.labels(state="running").set(len(self.informers))
        return started, stopped

    def relist(self, which: Callable[[ApiResource], bool] | None = None) -> list[str]:
        """Make the informers of the resources `which` selects (all by default) list again."""
        with self._lock:
            chosen = [i for i in self.informers.values() if which is None or which(i.resource)]
        for informer in chosen:
            informer.relist()
        return sorted(i.name for i in chosen)

    def stop(self, timeout: float = 2.0) -> None:
        with self._lock:
            informers = list(self.informers.values())
            self.informers.clear()
        for informer in informers:
            informer.stop()
        for informer in informers:
            informer.join(timeout)
        INFORMER_COUNT.labels(state="running").set(0)
