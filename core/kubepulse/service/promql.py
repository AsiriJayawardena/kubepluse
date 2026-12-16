"""A small PromQL HTTP client for the metrics store (VictoriaMetrics or Prometheus).

Reads only: `query` (instant) and `query_range`. Every call has a timeout, bounded retries with
jitter, and the `kubepulse_core_promql_*` metrics. Retries cover connection failures, timeouts,
429 and 5xx; a 4xx answer (a bad query) is final. Failures become `PromqlError` with a `kind` the
API maps to a problem, and with a message that never carries the URL, the query or the response
body (the URL may hold credentials; the response may hold label values).

It uses the standard library, so core takes on no dependency, and it is blocking: callers run it
with `asyncio.to_thread`, never on the event loop. Environment proxies and redirects are not
followed: the store is an in-cluster endpoint named in the configuration.

Credentials (`--metrics-auth-dir`, `service/metrics_auth.py`): `auth` returns the `Authorization`
value (`Basic ...`), asked before every request so rotated files take effect at once. The client
only ever requests `base_url` plus a fixed path, and follows no redirect or proxy, so the header
goes to the configured store and nowhere else. A 401 or 403 is a `query` error whose message says
the credentials were refused, without them.
"""

from __future__ import annotations

import json
import math
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Final, Literal

from kubepulse.service.kube import RetryPolicy
from kubepulse.service.metrics import PROMQL_ERRORS, PROMQL_REQUEST_SECONDS, PROMQL_REQUESTS

DEFAULT_TIMEOUT: Final = 10.0
MAX_BODY_BYTES: Final = 16 * 1024 * 1024
DEFAULT_RETRY: Final = RetryPolicy(attempts=3, base_seconds=0.2, max_seconds=2.0)

ErrorKind = Literal["unavailable", "timeout", "bad_response", "query", "too_large"]


class PromqlError(Exception):
    """The metrics store could not answer. `kind` says why; the message is safe to log."""

    def __init__(self, kind: ErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind: ErrorKind = kind


@dataclass(frozen=True)
class Sample:
    """One instant-vector element."""

    labels: dict[str, str]
    ts: float
    value: float


@dataclass(frozen=True)
class Series:
    """One range-matrix element; NaN and infinite samples are already dropped."""

    labels: dict[str, str]
    points: list[tuple[float, float]]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def validate_url(url: str) -> str:
    """A normalised base URL, or ValueError (the value is not echoed)."""
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("the metrics store URL must be an http or https URL")
    return url.strip().rstrip("/")


def _number(raw: Any) -> float | None:
    """A sample value as a finite float, or None (NaN, infinities, junk)."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


class PromqlClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        retry: RetryPolicy = DEFAULT_RETRY,
        sleep: Callable[[float], None] = time.sleep,
        auth: Callable[[], str | None] | None = None,
    ) -> None:
        self.base_url = validate_url(base_url)
        self.timeout = timeout
        self.retry = retry
        self._sleep = sleep
        self._auth = auth
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())

    def __repr__(self) -> str:
        return f"PromqlClient(auth={self._auth is not None})"

    # ------------------------------------------------------------ public calls

    def query(
        self,
        expr: str,
        *,
        at: float | None = None,
        attempts: int | None = None,
        timeout: float | None = None,
    ) -> list[Sample]:
        """An instant query. Only vector results are accepted. `timeout` overrides the client's."""
        params = {"query": expr}
        if at is not None:
            params["time"] = f"{at:.3f}"
        data = self._get("query", "/api/v1/query", params, attempts, timeout)
        if data.get("resultType") != "vector":
            raise PromqlError("bad_response", "the metrics store did not return a vector")
        samples: list[Sample] = []
        for element in _results(data):
            pair = element.get("value")
            if not isinstance(pair, list) or len(pair) != 2:
                raise PromqlError("bad_response", "the metrics store returned a malformed sample")
            ts, value = _number(pair[0]), _number(pair[1])
            if ts is None or value is None:
                continue
            samples.append(Sample(_labels(element), ts, value))
        return samples

    def query_range(self, expr: str, start: float, end: float, step: float) -> list[Series]:
        """A range query. Only matrix results are accepted."""
        params = {"query": expr, "start": f"{start:.3f}", "end": f"{end:.3f}", "step": f"{step:g}"}
        data = self._get("query_range", "/api/v1/query_range", params, None, None)
        if data.get("resultType") != "matrix":
            raise PromqlError("bad_response", "the metrics store did not return a matrix")
        series: list[Series] = []
        for element in _results(data):
            values = element.get("values")
            if not isinstance(values, list):
                raise PromqlError("bad_response", "the metrics store returned a malformed series")
            points: list[tuple[float, float]] = []
            for pair in values:
                if not isinstance(pair, list) or len(pair) != 2:
                    raise PromqlError("bad_response", "the metrics store returned a malformed sample")
                ts, value = _number(pair[0]), _number(pair[1])
                if ts is not None and value is not None:
                    points.append((ts, value))
            series.append(Series(_labels(element), points))
        return series

    def ping(self, *, timeout: float | None = None) -> bool:
        """True when the store answers a trivial query. One attempt, bounded by `timeout` (the
        client's own when None), for the readiness check."""
        try:
            self.query("vector(1)", attempts=1, timeout=timeout)
        except PromqlError:
            return False
        return True

    # ------------------------------------------------------------ transport

    def _get(
        self, op: str, path: str, params: dict[str, str], attempts: int | None, timeout: float | None
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}?{urllib.parse.urlencode(params)}"
        total = max(1, attempts if attempts is not None else self.retry.attempts)
        last: PromqlError | None = None
        for attempt in range(total):
            started = time.monotonic()
            try:
                data = self._once(url, self.timeout if timeout is None else timeout)
            except PromqlError as exc:
                PROMQL_REQUEST_SECONDS.labels(op=op).observe(time.monotonic() - started)
                PROMQL_REQUESTS.labels(op=op, result="error").inc()
                PROMQL_ERRORS.labels(op=op, kind=exc.kind).inc()
                last = exc
                if exc.kind in ("query", "bad_response", "too_large") or attempt + 1 >= total:
                    raise
                self._sleep(self.retry.delay(attempt))
                continue
            PROMQL_REQUEST_SECONDS.labels(op=op).observe(time.monotonic() - started)
            PROMQL_REQUESTS.labels(op=op, result="ok").inc()
            return data
        raise last or PromqlError("unavailable", "the metrics store did not answer")  # pragma: no cover

    def _once(self, url: str, timeout: float) -> dict[str, Any]:
        headers = {"Accept": "application/json"}
        credential = self._auth() if self._auth is not None else None
        if credential:
            headers["Authorization"] = credential
        request = urllib.request.Request(url, headers=headers, method="GET")  # noqa: S310
        try:
            with self._opener.open(request, timeout=timeout) as response:
                body = response.read(MAX_BODY_BYTES + 1)
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == 429 or exc.code >= 500:
                raise PromqlError("unavailable", f"the metrics store answered {exc.code}") from None
            if exc.code in (401, 403):
                raise PromqlError(
                    "query",
                    f"the metrics store refused the credentials ({exc.code}); check --metrics-auth-dir",
                ) from None
            raise PromqlError("query", f"the metrics store rejected the query ({exc.code})") from None
        except TimeoutError:
            raise PromqlError("timeout", "the metrics store timed out") from None
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError | socket.timeout):
                raise PromqlError("timeout", "the metrics store timed out") from None
            raise PromqlError("unavailable", "the metrics store is unreachable") from None
        except OSError:
            raise PromqlError("unavailable", "the metrics store is unreachable") from None
        if len(body) > MAX_BODY_BYTES:
            raise PromqlError("too_large", "the metrics store answer is too large")
        try:
            document = json.loads(body)
        except ValueError:
            raise PromqlError("bad_response", "the metrics store answer is not JSON") from None
        if not isinstance(document, dict) or document.get("status") != "success":
            raise PromqlError("query", "the metrics store reported an error")
        data = document.get("data")
        if not isinstance(data, dict):
            raise PromqlError("bad_response", "the metrics store answer has no data")
        return data


def _results(data: dict[str, Any]) -> list[dict[str, Any]]:
    result = data.get("result")
    if not isinstance(result, list) or not all(isinstance(r, dict) for r in result):
        raise PromqlError("bad_response", "the metrics store answer has no result list")
    return result


def _labels(element: dict[str, Any]) -> dict[str, str]:
    metric = element.get("metric")
    if not isinstance(metric, dict):
        return {}
    return {str(k): str(v) for k, v in metric.items()}
