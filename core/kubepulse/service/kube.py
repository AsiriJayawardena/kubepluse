"""The Kubernetes API layer of kubepulse-core.

Everything core sends to the API server goes through a `KubeClient`: discovery, list, watch, Lease
operations, CR creation and status patches. Core works on raw JSON objects (snapshots are raw
objects), so the official client is used only for kubeconfig or in-cluster authentication and its
HTTP transport; its typed models are never used.

Rules enforced here:
- `check_path` refuses any request whose path names a `secrets` resource, in any API group
  (AGENTS.md rule 13; data-formats §1). The fake client used in tests calls it too.
- Every request has a timeout. Requests are retried with exponential backoff and jitter on
  connection errors, 429 and 503, and also on 500/502/504 when the method is GET or PATCH (merge
  patches are idempotent). `retry=False` sends one attempt only (Lease calls: a retry loop would
  outlive the renew deadline).
- A failure while reading or decoding a response body is a `KubeApiError(0, ...)` like any other
  transport failure, so callers have one exception type to handle.
- Every request is counted in `kubepulse_core_kube_requests_total{verb,code}` and timed.
- Error messages carry the HTTP status and the API's short `reason` only, never response bodies,
  object content or credentials. The API's longer sentence is kept apart, in `KubeApiError.message`.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import random
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol
from urllib.parse import quote

from kubepulse.service.metrics import KUBE_REQUEST_SECONDS, KUBE_REQUESTS

log = logging.getLogger(__name__)

IN_CLUSTER_TOKEN: Final = Path("/var/run/secrets/kubernetes.io/serviceaccount/token")
DEFAULT_TIMEOUT: Final = 30.0
RETRY_STATUSES: Final = frozenset({0, 429, 503})
RETRY_STATUSES_GET: Final = frozenset({500, 502, 504})
# Merge patches are idempotent, so a PATCH is retried on the same statuses as a GET.
RETRYABLE_METHODS: Final = frozenset({"GET", "PATCH"})
# How much of the API server's message an error keeps: some messages quote the whole object.
MAX_MESSAGE: Final = 16_384


class KubeApiError(Exception):
    """A failed API request. `status` is the HTTP status, or 0 when no response arrived.

    `message` is the API server's own sentence, for example which webhook refused and why. It can
    quote object content, so it is no part of `str` or `repr`, and core never logs it. Whoever shows
    it cleans it first (`kubepulse.fixer.privacy`).
    """

    def __init__(
        self, status: int, reason: str, *, method: str = "", path: str = "", message: str = ""
    ) -> None:
        self.status = status
        self.reason = reason
        self.method = method
        self.path = path
        self.message = message
        super().__init__(f"{method} {path}: {status} {reason}".strip())


class ForbiddenPathError(RuntimeError):
    """A request would touch a resource core must never request (Secrets)."""


def check_path(path: str) -> None:
    """Raise ForbiddenPathError if `path` addresses `secrets` in any API group or namespace."""
    segments = [s for s in path.split("?", 1)[0].split("/") if s]
    if any(segment.lower() == "secrets" for segment in segments):
        raise ForbiddenPathError("kubepulse-core never requests Secrets")


class WatchStream(Protocol):
    """An open watch. Iterating yields decoded watch events; `close` may be called from any thread."""

    def __iter__(self) -> Iterator[dict[str, Any]]: ...

    def close(self) -> None: ...


class KubeClient(Protocol):
    """What core needs from the API server."""

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        body: Any = None,
        content_type: str = "application/json",
        timeout: float = DEFAULT_TIMEOUT,
        retry: bool = True,
        accept: str | None = None,
    ) -> Any: ...

    def watch(
        self, path: str, *, query: Mapping[str, str], timeout: float, accept: str | None = None
    ) -> WatchStream: ...


# ---------------------------------------------------------------- helpers over any client


def server_version(client: KubeClient) -> str | None:
    """`gitVersion` from `/version`, or None when the server does not say."""
    doc = client.request("GET", "/version", timeout=10.0)
    version = doc.get("gitVersion") if isinstance(doc, Mapping) else None
    return version if isinstance(version, str) else None


def resource_path(
    group: str, version: str, plural: str, *, namespace: str | None = None, name: str = ""
) -> str:
    """REST path of a collection (or of one object when `name` is given)."""
    base = f"/api/{version}" if not group else f"/apis/{group}/{version}"
    if namespace:
        base += f"/namespaces/{quote(namespace, safe='')}"
    base += f"/{plural}"
    if name:
        base += f"/{quote(name, safe='')}"
    return base


def _status_text(data: bytes, field: str) -> str:
    """A text field of a Kubernetes Status body, or "" when the body is not one."""
    try:
        doc = json.loads(data.decode("utf-8")) if data else None
    except (UnicodeDecodeError, ValueError):
        doc = None
    value = doc.get(field) if isinstance(doc, Mapping) else None
    return value if isinstance(value, str) else ""


def _status_reason(data: bytes, fallback: str) -> str:
    """The `reason` of a Kubernetes Status body (for example `Forbidden`), never its message."""
    return _status_text(data, "reason") or fallback or "error"


def _read_body(raw: Any, method: str, path: str) -> bytes:
    """Read and release a response. Any transport failure while reading is a status-0 KubeApiError."""
    try:
        data = raw.read()
    except Exception as exc:  # noqa: BLE001 - urllib3 raises ProtocolError, ReadTimeoutError, SSLError...
        raise KubeApiError(
            0, f"response read failed ({exc.__class__.__name__})", method=method, path=path
        ) from None
    finally:
        with contextlib.suppress(Exception):  # best effort
            raw.release_conn()
    return data if isinstance(data, bytes) else b""


def _decode_body(data: bytes, method: str, path: str) -> Any:
    try:
        return json.loads(data.decode("utf-8")) if data else None
    except (UnicodeDecodeError, ValueError) as exc:
        raise KubeApiError(
            0, f"response read failed ({exc.__class__.__name__})", method=method, path=path
        ) from None


@dataclass(frozen=True)
class RetryPolicy:
    attempts: int = 3
    base_seconds: float = 0.5
    max_seconds: float = 8.0

    def delay(self, attempt: int, rng: Callable[[], float] = random.random) -> float:
        """Exponential backoff with full jitter in [0.5, 1.5) of the step."""
        step = min(self.max_seconds, self.base_seconds * (2**attempt))
        return float(step * (0.5 + rng()))


# ---------------------------------------------------------------- the real client


class _RestWatchStream:
    def __init__(self, response: Any) -> None:
        self._response = response
        self._closed = threading.Event()

    def __iter__(self) -> Iterator[dict[str, Any]]:
        buffer = b""
        try:
            for chunk in self._response.stream(65536, decode_content=True):
                if self._closed.is_set():
                    return
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    if line.strip():
                        event = json.loads(line.decode("utf-8"))
                        if isinstance(event, dict):
                            yield event
            if buffer.strip() and not self._closed.is_set():
                event = json.loads(buffer.decode("utf-8"))
                if isinstance(event, dict):
                    yield event
        except Exception as exc:  # noqa: BLE001 - urllib3 raises many types; normalise them
            if self._closed.is_set():
                return
            raise KubeApiError(0, f"watch stream ended ({exc.__class__.__name__})") from None
        finally:
            self._release()

    def close(self) -> None:
        self._closed.set()
        shutdown = getattr(self._response, "shutdown", None)
        if callable(shutdown):
            with contextlib.suppress(Exception):  # best effort from another thread
                shutdown()
        self._release()

    def _release(self) -> None:
        with contextlib.suppress(Exception):  # best effort
            self._response.release_conn()


class RestKubeClient:
    """KubeClient over the official client's authentication and HTTP transport."""

    def __init__(
        self,
        api_client: Any,
        *,
        retry: RetryPolicy | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._api = api_client
        self._retry = retry or RetryPolicy()
        self._sleep = sleep

    @classmethod
    def from_kubeconfig(cls, context: str, kubeconfig: str | None = None) -> RestKubeClient:
        """Use one kubeconfig context. The context must be named: core never uses the current one."""
        from kubernetes import client as k8s_client_module
        from kubernetes import config as k8s_config_module

        k8s_client: Any = k8s_client_module
        k8s_config: Any = k8s_config_module
        configuration = k8s_client.Configuration()
        k8s_config.load_kube_config(
            config_file=kubeconfig, context=context, client_configuration=configuration, persist_config=False
        )
        return cls(k8s_client.ApiClient(configuration=configuration))

    @classmethod
    def in_cluster(cls) -> RestKubeClient:
        """Use the pod's service account (token, CA and API address from the environment)."""
        from kubernetes import client as k8s_client_module
        from kubernetes import config as k8s_config_module

        k8s_client: Any = k8s_client_module
        k8s_config: Any = k8s_config_module
        configuration = k8s_client.Configuration()
        k8s_config.load_incluster_config(client_configuration=configuration)
        return cls(k8s_client.ApiClient(configuration=configuration))

    def _send(
        self,
        method: str,
        path: str,
        query: Mapping[str, str] | None,
        body: Any,
        content_type: str,
        timeout: float | tuple[float, float],
        accept: str | None = None,
    ) -> Any:
        """One HTTP exchange; returns the urllib3 response with its body unread. `accept` replaces
        the `Accept` header (the metadata-only forms of data-formats §1, "Large-cluster mode")."""
        check_path(path)
        headers = {"Accept": accept or "application/json"}
        if body is not None:
            headers["Content-Type"] = content_type
        verb, url, header_params, _, _ = self._api.param_serialize(
            method=method,
            resource_path=path,
            query_params=list(query.items()) if query else None,
            header_params=headers,
            auth_settings=["BearerToken"],
        )
        try:
            response = self._api.call_api(
                verb, url, header_params=header_params, body=body, _request_timeout=timeout
            )
        except Exception as exc:  # noqa: BLE001 - transport errors (urllib3, ssl) become status 0
            raise KubeApiError(
                0, f"unreachable ({exc.__class__.__name__})", method=method, path=path
            ) from None
        return response.response

    def request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, str] | None = None,
        body: Any = None,
        content_type: str = "application/json",
        timeout: float = DEFAULT_TIMEOUT,
        retry: bool = True,
        accept: str | None = None,
    ) -> Any:
        verb = method.upper()
        attempts = self._retry.attempts if retry else 1
        attempt = 0
        while True:
            started = time.monotonic()
            code = 0
            try:
                raw = self._send(verb, path, query, body, content_type, timeout, accept)
                code = int(raw.status)
                data = _read_body(raw, verb, path)
                if 200 <= code < 300:
                    return _decode_body(data, verb, path)
                raise KubeApiError(
                    code,
                    _status_reason(data, str(raw.reason or "")),
                    method=verb,
                    path=path,
                    message=_status_text(data, "message")[:MAX_MESSAGE],
                )
            except KubeApiError as exc:
                code = exc.status
                retryable = exc.status in RETRY_STATUSES or (
                    verb in RETRYABLE_METHODS and exc.status in RETRY_STATUSES_GET
                )
                if not retryable or attempt + 1 >= attempts:
                    raise
                delay = self._retry.delay(attempt)
                log.debug("retrying %s %s after %s in %.1fs", verb, path, exc.status, delay)
                self._sleep(delay)
                attempt += 1
            finally:
                KUBE_REQUESTS.labels(verb=verb, code=str(code)).inc()
                KUBE_REQUEST_SECONDS.labels(verb=verb).observe(time.monotonic() - started)

    def watch(
        self, path: str, *, query: Mapping[str, str], timeout: float, accept: str | None = None
    ) -> WatchStream:
        started = time.monotonic()
        code = 0
        try:
            raw = self._send(
                "GET", path, {**query, "watch": "1"}, None, "application/json", (10.0, timeout), accept
            )
            code = int(raw.status)
            if not 200 <= code < 300:
                data = _read_body(raw, "WATCH", path)
                raise KubeApiError(
                    code, _status_reason(data, str(raw.reason or "")), method="WATCH", path=path
                )
            return _RestWatchStream(raw)
        except KubeApiError as exc:
            code = exc.status
            raise
        finally:
            KUBE_REQUESTS.labels(verb="WATCH", code=str(code)).inc()
            KUBE_REQUEST_SECONDS.labels(verb="WATCH").observe(time.monotonic() - started)


def in_cluster() -> bool:
    """True inside a pod: the API server address is in the environment and a token is mounted."""
    return bool(os.environ.get("KUBERNETES_SERVICE_HOST")) and IN_CLUSTER_TOKEN.is_file()
