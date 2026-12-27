"""`openai-compatible`: one code path for Ollama, vLLM, LM Studio and hosted endpoints.

`POST {baseUrl}/chat/completions` with the redacted messages (llm-remediation skill):

- **Structured output:** the first request asks for JSON-schema output through `response_format`
  (`{"type": "json_schema", "json_schema": {"name", "schema", "strict": false}}`). A server that
  rejects it (400, 404, 415 or 422 before structured output ever worked) gets the same request
  once more without `response_format`; the prompt already asks for JSON matching the schema, and
  the validation chain checks the answer locally. The provider remembers the outcome.
- **Parameters:** `temperature`, `max_tokens` and `seed` (only when set) from the config;
  `remediation.provider.timeoutSeconds` bounds each request in total.
- **Retries:** only 429 and 5xx, at most `max_retries` times, after `Retry-After` (seconds) or an
  exponential backoff, capped. Timeouts, transport errors, 401/403 and other 4xx are not retried.
- **Credentials:** `Authorization: Bearer <key>` only when the key file holds a key. Redirects are
  not followed, so the key goes to `baseUrl` and nowhere else. Environment settings are not used
  either (`trust_env=False`): no `HTTP(S)_PROXY`, no `.netrc` credentials, no `SSL_CERT_FILE`, so
  neither a proxy nor a netrc entry injected into the pod's environment can see or change what is
  sent. Errors never carry the key, the prompt or a response body.
- **Route** (config.md, "Reaching the model provider"): `route`, when given, is asked before every
  request, on a thread, for the addresses to connect to; core's is `service/provideraddress.py`.
  Only the connection changes: the `Host` header and the TLS server name, which the certificate is
  checked against, stay the URL's host. The addresses are tried in order while connecting fails,
  never once a request may have been sent, and together they are one attempt within
  `timeoutSeconds`. A `route` that returns None leaves the URL's host to httpx; one that raises (no
  usable address) is a transport error, as for a host name that does not resolve. Errors never carry
  an address either.
- **Usage:** `usage.prompt_tokens` and `usage.completion_tokens` when the server returns them.
- **Audit:** every attempt goes to `on_attempt` as soon as it is recorded, before the next request,
  the backoff sleep, a raise or the return. A request cancelled before the server answered is
  recorded as `cancelled`.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import ssl
import time
from collections.abc import Awaitable, Callable, Sequence
from typing import Any, Final, Protocol

import certifi
import httpx

from kubepulse import __version__
from kubepulse.remediation.provider import (
    Attempt,
    AttemptSink,
    JsonSchema,
    Message,
    ProviderError,
    ProviderResult,
)
from kubepulse.snapshot.formats import utc_now

log = logging.getLogger(__name__)

NAME: Final = "openai-compatible"
MAX_RESPONSE_BYTES: Final = 4 * 1024 * 1024
FALLBACK_STATUSES: Final = frozenset({400, 404, 415, 422})
CONNECT_SECONDS: Final = 5.0  # what an address that never answers may cost while another one is left


class ConnectionRoute(Protocol):
    """Where one request may open its connection: addresses, in the order to try them."""

    @property
    def addresses(self) -> Sequence[str]: ...


RouteSource = Callable[[], ConnectionRoute | None]  # asked before every request


@functools.cache
def _tls_context() -> ssl.SSLContext:
    """httpx's default verification (certifi's CA bundle), built once: building it costs ~0.7 s."""
    return ssl.create_default_context(cafile=certifi.where())


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after", "").strip()
    if value.isdigit():
        return float(value)
    return None


def _record(
    attempts: list[Attempt], ts: str, started: float, structured: bool, outcome: str, **values: Any
) -> Attempt:
    """Append one attempt (one HTTP request), timed from `started`."""
    record = Attempt(
        ts=ts,
        latency_ms=int((time.monotonic() - started) * 1000),
        outcome=outcome,
        structured_output=structured,
        **values,
    )
    attempts.append(record)
    return record


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _content(data: Any) -> tuple[str, str | None, int | None, int | None]:
    """(content, model, tokens_in, tokens_out) from a chat-completions body; ValueError if malformed."""
    if not isinstance(data, dict):
        raise ValueError("not an object")
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ValueError("no choices")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise ValueError("no message")
    raw = message.get("content")
    if isinstance(raw, str):
        content = raw
    elif raw is None:
        content = ""  # a refusal: the schema step reports it
    elif isinstance(raw, list):
        content = "".join(str(p.get("text", "")) for p in raw if isinstance(p, dict))
    else:
        raise ValueError("content is not text")
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    assert isinstance(usage, dict)  # noqa: S101 - narrowed above
    model = data.get("model") if isinstance(data.get("model"), str) else None
    return (
        content,
        model,
        _int_or_none(usage.get("prompt_tokens")),
        _int_or_none(usage.get("completion_tokens")),
    )


class OpenAICompatibleProvider:
    name = NAME

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        timeout_seconds: float,
        api_key: Callable[[], str | None] | None = None,
        max_retries: int = 2,
        backoff_seconds: float = 1.0,
        max_backoff_seconds: float = 30.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        trust_env: bool = False,
        route: RouteSource | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_seconds = float(timeout_seconds)
        self._api_key = api_key or (lambda: None)
        self.max_retries = max_retries
        self.backoff_seconds = backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self._sleep = sleep
        self._trust_env = trust_env
        self._route = route
        self.structured_output: bool | None = None  # None: not known yet

    def __repr__(self) -> str:
        return f"OpenAICompatibleProvider(model={self.model!r})"

    @property
    def max_attempts(self) -> int:
        """Requests one call can send: retries plus the structured-output fallback."""
        return self.max_retries + 2

    def _headers(self) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": f"kubepulse-core/{__version__}",
        }
        key = self._api_key()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _body(
        self,
        messages: Sequence[Message],
        schema: JsonSchema,
        *,
        structured: bool,
        temperature: float,
        max_tokens: int,
        seed: int | None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
            "temperature": temperature,
            "max_tokens": max_tokens,
            "stream": False,
        }
        if seed is not None:
            body["seed"] = seed
        if structured:
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "kubepulse_suggestion", "schema": dict(schema), "strict": False},
            }
        return body

    async def _addresses(self) -> Sequence[str | None]:
        """Where this request may connect, in order. None is the URL's host, left to httpx."""
        if self._route is None:
            return (None,)
        try:
            route = await asyncio.to_thread(self._route)  # it may ask DNS, which blocks
        except Exception as exc:  # noqa: BLE001 - audited by the caller; its message could name the host
            log.warning("no address for the model provider (%s)", exc.__class__.__name__)
            return ()
        return (None,) if route is None else route.addresses

    async def _post(self, client: httpx.AsyncClient, body: dict[str, Any]) -> tuple[int, bytes, float | None]:
        """One request, to the first address that accepts the connection."""
        async with asyncio.timeout(self.timeout_seconds):
            addresses = await self._addresses()
            for number, address in enumerate(addresses, start=1):
                last = number == len(addresses)
                try:
                    return await self._send(
                        client, body, address, connect=self.timeout_seconds if last else CONNECT_SECONDS
                    )
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    if last:
                        raise
                    # Nothing was sent yet, so the next address may have the request.
            raise httpx.ConnectError("no address for the provider")

    async def _send(
        self, client: httpx.AsyncClient, body: dict[str, Any], address: str | None, *, connect: float
    ) -> tuple[int, bytes, float | None]:
        """POST to the URL's host (`address` None), or to `address` in that host's name."""
        url = httpx.URL(f"{self.base_url}/chat/completions")
        headers = self._headers()
        extensions = {}
        if address is not None:
            headers["Host"] = url.netloc.decode("ascii")
            extensions["sni_hostname"] = url.raw_host.decode("ascii")  # the certificate is checked for it too
            url = url.copy_with(host=address)
        timeout = httpx.Timeout(self.timeout_seconds, connect=connect)
        async with client.stream(
            "POST", url, json=body, headers=headers, timeout=timeout, extensions=extensions
        ) as response:
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > MAX_RESPONSE_BYTES:
                    return response.status_code, b"", None
                chunks.append(chunk)
            return response.status_code, b"".join(chunks), _retry_after(response)

    async def complete(
        self,
        messages: Sequence[Message],
        schema: JsonSchema,
        *,
        temperature: float,
        max_tokens: int,
        seed: int | None,
        on_attempt: AttemptSink | None = None,
    ) -> ProviderResult:
        attempts: list[Attempt] = []
        structured = self.structured_output is not False
        retries = 0
        timeout = httpx.Timeout(self.timeout_seconds)

        async def emit(record: Attempt) -> None:
            if on_attempt is not None:
                await on_attempt(record)

        # Loading the CA bundle reads and parses a file (about 0.7 s the first time): never on the loop.
        tls = await asyncio.to_thread(_tls_context)
        async with httpx.AsyncClient(
            timeout=timeout, follow_redirects=False, trust_env=self._trust_env, verify=tls
        ) as client:
            while True:
                body = self._body(
                    messages,
                    schema,
                    structured=structured,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    seed=seed,
                )
                attempt = functools.partial(_record, attempts, utc_now(), time.monotonic(), structured)
                try:
                    status, raw, retry_after = await self._post(client, body)
                except (TimeoutError, httpx.TimeoutException):
                    await emit(attempt("timeout", error=f"no answer within {self.timeout_seconds:g}s"))
                    raise ProviderError(
                        "timeout", f"the provider did not answer within {self.timeout_seconds:g}s", attempts
                    ) from None
                except httpx.HTTPError as exc:
                    await emit(attempt("transport_error", error=exc.__class__.__name__))
                    raise ProviderError(
                        "transport", f"cannot reach the provider ({exc.__class__.__name__})", attempts
                    ) from None
                except asyncio.CancelledError:
                    # The request may have reached the provider: audit it, then keep cancelling.
                    await emit(attempt("cancelled", error="cancelled before the provider answered"))
                    raise

                if 200 <= status < 300:
                    try:
                        if not raw:
                            raise ValueError("empty or oversized body")
                        content, model, tokens_in, tokens_out = _content(json.loads(raw))
                    except (ValueError, UnicodeDecodeError):
                        await emit(
                            attempt("malformed", error="the response is not a chat-completions document")
                        )
                        raise ProviderError(
                            "malformed",
                            "the provider's response is not a chat-completions document",
                            attempts,
                        ) from None
                    await emit(
                        attempt(
                            "ok",
                            response=content,
                            tokens_in=tokens_in,
                            tokens_out=tokens_out,
                            model=model or self.model,
                        )
                    )
                    if structured:
                        self.structured_output = True
                    return ProviderResult(
                        content=content,
                        model=model or self.model,
                        attempts=tuple(attempts),
                        structured_output=structured,
                        tokens_in=tokens_in,
                        tokens_out=tokens_out,
                    )

                await emit(attempt(f"http_{status}", error=f"HTTP {status}"))
                if status in (401, 403):
                    raise ProviderError(
                        "auth",
                        f"the provider refused the credentials (HTTP {status}); "
                        "check remediation.provider.apiKeySecret",
                        attempts,
                    )
                if structured and status in FALLBACK_STATUSES and self.structured_output is not True:
                    self.structured_output = False  # ask for plain JSON and validate it locally
                    structured = False
                    continue
                if status == 429 or status >= 500:
                    if retries < self.max_retries:
                        retries += 1
                        delay = (
                            retry_after
                            if retry_after is not None
                            else self.backoff_seconds * 2 ** (retries - 1)
                        )
                        await self._sleep(min(delay, self.max_backoff_seconds))
                        continue
                    kind = "rate_limited" if status == 429 else "server"
                    raise ProviderError(
                        kind, f"the provider answered HTTP {status} after {retries + 1} attempts", attempts
                    )
                raise ProviderError("client", f"the provider refused the request (HTTP {status})", attempts)
