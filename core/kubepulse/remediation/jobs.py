"""Remediation jobs: `POST /findings/{id}/remediations` runs one in the background (api.md).

A job is advise-only. It reads core's cluster cache and the KB, sends a redacted pack to the
provider, validates the answer and stores the Suggestion and ValidationReport. There is no code
path that applies anything to a cluster: this module holds no cluster client.

- **Limits** (`remediation.limits`): counted in the store over queued and running jobs, so every
  replica sharing the store sees the same numbers. Over `perFinding`: 409; over `concurrentJobs`:
  429. Jobs stuck past their deadline (a replica died) are failed as `interrupted` first.
- **Stale jobs** are also swept at start-up (`sweep(at_startup=True)`: every active job with a
  single-writer SQLite store, whose one replica just started; past-deadline jobs otherwise) and by
  the leader's daily retention job, so a crashed job never keeps "Suggest a fix" busy. Updates are
  conditional on the job still being active, so a swept job never flips back to completed.
- **States:** queued, running, then completed (validation ran, valid or not) or failed (no usable
  answer). Each change is stored and announced as SSE `remediation.updated` (ids and state only).
  The pack (ids, kinds, sources, metadata) is stored as soon as it is built.
- **Second try:** when a check stops the patch, the engine asks once more (`remediation.suggest.secondTry`,
  data-formats §6). The first answer and its report are stored before the second question is sent. The
  time limit of the job (`deadline_seconds`) covers both: the second question is sent only when one more
  answer fits, and is cut off at the limit.
- **Audit:** one ProviderCall record per HTTP request sent, retries and fallbacks included, written
  as each request finishes, before the next one is sent (AGENTS.md rule 16). A cancelled job or a
  validation crash therefore loses no record. Prompts in the audit are the redacted ones.
- **Logs:** job ids, states and exception classes only; never prompts, responses or keys.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from kubepulse.kb.loader import KnowledgeBase
from kubepulse.remediation.credentials import ApiKeyFile
from kubepulse.remediation.engine import (
    NO_TIME,
    EngineConfig,
    Outcome,
    Try,
    provider_call,
    suggest,
    tries_document,
)
from kubepulse.remediation.metrics import (
    JOB_RESULTS,
    JOBS,
    PROVIDER_REQUESTS,
    PROVIDER_SECONDS,
    SECOND_TRIES,
)
from kubepulse.remediation.openai_compatible import OpenAICompatibleProvider, RouteSource
from kubepulse.remediation.pack import GroundingPack
from kubepulse.remediation.provider import Attempt, LLMProvider
from kubepulse.remediation.validate import ChainConfig, ChainResult
from kubepulse.service.settings import Settings
from kubepulse.snapshot.formats import utc_now
from kubepulse.snapshot.model import Snapshot
from kubepulse.store.repo import LimitError, Store

log = logging.getLogger(__name__)

MAX_RETRIES: Final = 2
MAX_BACKOFF_SECONDS: Final = 30.0
STOP_TIMEOUT: Final = 2.0
RETRY_AFTER_SECONDS: Final = 10
INTERRUPTED: Final = "interrupted: core stopped"


class JobRefused(Exception):
    """A request the API answers with a problem document (status, problem type, detail)."""

    def __init__(
        self,
        status: int,
        problem_type: str,
        detail: str,
        *,
        headers: dict[str, str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status = status
        self.problem_type = problem_type
        self.detail = detail
        self.headers = headers
        self.extra = extra or {}


def engine_config(settings: Settings) -> EngineConfig:
    cfg = settings.remediation
    return EngineConfig(
        temperature=cfg.provider.temperature,
        max_tokens=cfg.provider.max_tokens,
        seed=cfg.provider.seed,
        max_context_tokens=cfg.grounding.max_context_tokens,
        release_notes=cfg.grounding.release_notes.enabled,
        redaction_enabled=cfg.redaction.enabled,
        mask=tuple(cfg.redaction.mask),
        chain=ChainConfig(
            kubeconform=cfg.validation.kubeconform,
            dry_run=cfg.validation.dry_run,
            policy_engine=cfg.validation.policy.engine,
        ),
        second_try=cfg.suggest.second_try,
        answer_seconds=float(cfg.provider.timeout_seconds),
    )


def _result(chain: ChainResult) -> str:
    """How the self-metrics call a checked answer."""
    if chain.answer is not None and chain.answer.get("status") == "insufficient_context":
        return "insufficient_context"
    return "valid" if chain.valid else "invalid"


def default_providers(
    settings: Settings, api_key: ApiKeyFile | None, route: RouteSource | None = None
) -> dict[str, LLMProvider]:
    provider = settings.remediation.provider
    key = api_key or ApiKeyFile(None)
    return {
        provider.type: OpenAICompatibleProvider(
            base_url=provider.base_url,
            model=provider.model,
            timeout_seconds=provider.timeout_seconds,
            api_key=key.get,
            max_retries=MAX_RETRIES,
            max_backoff_seconds=MAX_BACKOFF_SECONDS,
            route=route,
        )
    }


def refresh_providers(
    providers: dict[str, LLMProvider],
    settings: Settings,
    api_key: ApiKeyFile,
    route: RouteSource | None = None,
) -> None:
    """Rebuild the default provider in place when a runtime override changed its model or timeout
    (config.md "Runtime overrides"). The endpoint, its route and the key are chart-only, so they
    never change here. A job already running keeps the provider object it started with."""
    config = settings.remediation.provider
    old = providers.get(config.type)
    if (
        isinstance(old, OpenAICompatibleProvider)
        and old.model == config.model
        and old.timeout_seconds == float(config.timeout_seconds)
    ):
        return
    fresh = default_providers(settings, api_key, route)[config.type]
    same_model = isinstance(old, OpenAICompatibleProvider) and old.model == config.model
    if (
        same_model
        and isinstance(old, OpenAICompatibleProvider)
        and isinstance(fresh, OpenAICompatibleProvider)
    ):
        fresh.structured_output = old.structured_output  # what the server was found to support
    providers[config.type] = fresh


class RemediationJobs:
    def __init__(
        self,
        *,
        settings: Settings,
        store: Store,
        snapshot: Callable[[], Snapshot],
        kb: Callable[[], KnowledgeBase],
        publish: Callable[[str, Mapping[str, Any]], None],
        ready: Callable[[], bool] = lambda: True,
        identity: str | None = None,
        providers: dict[str, LLMProvider] | None = None,
        default_provider: str | None = None,
        api_key: ApiKeyFile | None = None,
        route: RouteSource | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self._snapshot = snapshot
        self._kb = kb
        self._publish = publish
        self._ready = ready
        self.identity = identity
        self._api_key = api_key or ApiKeyFile(None)
        self._route = route  # how the provider's host is reached (`service/provideraddress.py`)
        self._own_providers = providers is None  # injected providers (tests) are never rebuilt
        self.providers: dict[str, LLMProvider] = (
            providers if providers is not None else default_providers(settings, self._api_key, route)
        )
        self.default_provider = default_provider or settings.remediation.provider.type
        self.config = engine_config(settings)
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def reconfigure(self, settings: Settings) -> None:
        """Take settings with new runtime overrides (`live` keys): mode, limits, request params,
        grounding, masks, and the provider's model and timeout. Jobs started later use them."""
        self.settings = settings
        self.config = engine_config(settings)
        if self._own_providers:
            refresh_providers(self.providers, settings, self._api_key, self._route)

    # ------------------------------------------------------------ helpers

    @property
    def enabled(self) -> bool:
        return self.settings.remediation.mode != "none"

    def deadline_seconds(self) -> float:
        """How long a job may stay queued or running before it counts as interrupted. A second try has to
        fit into it too."""
        timeout = float(self.settings.remediation.provider.timeout_seconds)
        return timeout * (MAX_RETRIES + 2) + MAX_BACKOFF_SECONDS * MAX_RETRIES + 60.0

    def _stale_before(self) -> str:
        return (datetime.now(UTC) - timedelta(seconds=self.deadline_seconds())).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _announce(self, doc: Mapping[str, Any]) -> None:
        validation = doc.get("validation") or {}
        self._publish(
            "remediation.updated",
            {
                "id": doc["id"],
                "finding_id": doc["finding_id"],
                "state": doc["state"],
                "valid": validation.get("valid") if doc["state"] == "completed" else None,
                "pull_request_state": (doc.get("pull_request") or {}).get("state"),
            },
        )

    def _gauge(self) -> None:
        JOBS.labels(state="active").set(sum(1 for t in self._tasks.values() if not t.done()))

    def _forget(self, job_id: str) -> Callable[[asyncio.Task[None]], None]:
        def done(_: asyncio.Task[None]) -> None:
            self._tasks.pop(job_id, None)
            self._gauge()

        return done

    async def _update(self, job_id: str, *, announce: bool = True, **values: Any) -> dict[str, Any] | None:
        """Store values of an active job; SSE `remediation.updated` only for state changes."""
        doc = await asyncio.to_thread(self.store.update_remediation, job_id, **values)
        if doc is not None and announce:
            self._announce(doc)
        return doc

    # ------------------------------------------------------------ requests

    async def submit(
        self,
        finding_id: str,
        *,
        grounded: bool,
        provider: str | None,
        actor: str,
        request_id: str | None,
    ) -> dict[str, Any]:
        """Queue a job and start it; returns the queued job. Raises JobRefused."""
        if not self.enabled:
            raise JobRefused(
                403, "remediation-disabled", "remediation is disabled (remediation.mode is none)"
            )
        name = provider or self.default_provider
        if name not in self.providers:
            raise JobRefused(
                400, "invalid-parameter", f"unknown provider; use {', '.join(sorted(self.providers))}"
            )
        finding = await asyncio.to_thread(self.store.get_finding, finding_id)
        if finding is None:
            raise JobRefused(404, "not-found", "finding not found")
        if not self._ready():
            raise JobRefused(
                503,
                "cache-not-synced",
                "the cluster cache is not synced yet; retry shortly",
                headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
            )
        chosen = self.providers[name]
        limits = self.settings.remediation.limits
        stale_before = self._stale_before()
        job_id = f"s_{secrets.token_hex(8)}"
        try:
            doc, swept = await asyncio.to_thread(
                self.store.start_remediation,
                remediation_id=job_id,
                finding_id=finding_id,
                grounded=grounded,
                provider=chosen.name,
                model=chosen.model,
                prompt_version=self.config.prompt_version,
                requested_by=actor,
                request_id=request_id,
                owner=self.identity,
                per_finding=limits.per_finding,
                concurrent=limits.concurrent_jobs,
                stale_before=stale_before,
            )
        except LimitError as exc:
            if exc.kind == "per_finding":
                raise JobRefused(
                    409,
                    "remediation-in-progress",
                    "a remediation job for this finding is already queued or running",
                    extra={"remediation_id": exc.active[0]},
                ) from None
            raise JobRefused(
                429,
                "too-many-jobs",
                f"{len(exc.active)} remediation jobs are queued or running "
                "(remediation.limits.concurrentJobs)",
                headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
            ) from None
        for interrupted in swept:
            log.warning("remediation %s: past its deadline, marked failed (interrupted)", interrupted["id"])
            self._announce(interrupted)
        self._announce(doc)
        task = asyncio.create_task(self._run(job_id, finding, name, grounded), name=f"remediation-{job_id}")
        self._tasks[job_id] = task
        task.add_done_callback(self._forget(job_id))
        self._gauge()
        log.info("remediation %s queued for finding %s (grounded=%s)", job_id, finding_id, grounded)
        return doc

    # ------------------------------------------------------------ the job

    async def _run(self, job_id: str, finding: dict[str, Any], provider_name: str, grounded: bool) -> None:
        provider = self.providers[provider_name]

        async def store_pack(pack: GroundingPack) -> None:
            await self._update(job_id, announce=False, pack=pack.stored())  # not a state change

        async def audit(asked: Try, attempt: Attempt, number: int) -> None:
            # Written before the provider sends anything else: a cancel or a crash later loses
            # nothing. A failure here raises and stops the job, so no unaudited request follows.
            PROVIDER_REQUESTS.labels(provider=provider.name, outcome=attempt.outcome).inc()
            PROVIDER_SECONDS.labels(provider=provider.name).observe(attempt.latency_ms / 1000.0)
            record = provider_call(
                asked, attempt, number, provider=provider, config=self.config, suggestion_id=job_id
            )
            await asyncio.to_thread(self.store.add_provider_calls, [record])

        def tries(outcome: Outcome) -> list[dict[str, Any]]:
            return tries_document(
                outcome,
                suggestion_id=job_id,
                finding_id=str(finding["id"]),
                provider=provider,
                grounded=grounded,
                created_at=utc_now(),
            )

        async def keep_first(outcome: Outcome) -> None:
            await self._update(job_id, announce=False, tries=tries(outcome))

        try:
            if await self._update(job_id, state="running", started_at=utc_now()) is None:
                log.warning("remediation %s: no longer queued (interrupted); not started", job_id)
                return
            deadline = time.monotonic() + self.deadline_seconds()
            entry = self._kb().by_id().get(str(finding.get("kb_id")))
            snapshot = await asyncio.to_thread(self._snapshot)
            outcome = await suggest(
                finding,
                entry,
                snapshot,
                provider,
                grounded=grounded,
                config=self.config,
                on_pack=store_pack,
                on_attempt=audit,
                on_second_try=keep_first,
                deadline=deadline,
            )
            self._count_second_try(job_id, outcome)
            chain, asked = outcome.chain, tries(outcome)
            if chain is None:
                JOB_RESULTS.labels(result="failed").inc()
                log.warning("remediation %s failed: no usable provider answer or validation result", job_id)
                await self._finish(
                    job_id,
                    state="failed",
                    error=outcome.error or "no answer",
                    pack=outcome.pack.stored(),
                    tries=asked,
                    completed_at=utc_now(),
                )
                return
            [counted] = [one for one in asked if one["counts"]]
            result = _result(chain)
            JOB_RESULTS.labels(result=result).inc()
            if await self._finish(
                job_id,
                state="completed",
                model=outcome.model or provider.model,
                suggestion=counted["suggestion"],
                validation=counted["validation"],
                valid=chain.valid,
                pack=outcome.pack.stored(),
                tries=asked,
                completed_at=utc_now(),
            ):
                log.info("remediation %s completed (%s, tries: %d)", job_id, result, len(asked))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a job failure is stored and shown, never lost
            JOB_RESULTS.labels(result="failed").inc()
            log.warning("remediation %s failed (%s)", job_id, exc.__class__.__name__)
            try:
                await self._finish(
                    job_id,
                    state="failed",
                    error=f"internal error ({exc.__class__.__name__})",
                    completed_at=utc_now(),
                )
            except Exception as store_exc:  # noqa: BLE001 - the stale sweep fails the job later
                log.error(
                    "remediation %s: cannot store the failure (%s)", job_id, store_exc.__class__.__name__
                )

    def _count_second_try(self, job_id: str, outcome: Outcome) -> None:
        if outcome.note is not None:
            log.info("remediation %s: %s", job_id, outcome.note)
            SECOND_TRIES.labels(result="no_time" if outcome.note == NO_TIME else "no_answer").inc()
        elif len(outcome.tries) > 1:
            chain = outcome.tries[1].chain
            answered = chain is not None and outcome.tries[1].answered
            SECOND_TRIES.labels(result=_result(chain) if chain and answered else "no_answer").inc()

    async def _finish(self, job_id: str, **values: Any) -> bool:
        """Store a job's final state; False (logged) when a sweep already failed it as interrupted."""
        if await self._update(job_id, **values) is None:
            log.warning("remediation %s: already failed as interrupted; its result is not stored", job_id)
            return False
        return True

    # ------------------------------------------------------------ lifecycle

    async def wait(self, job_id: str) -> None:
        """Wait for a job started by this replica (tests, harness)."""
        task = self._tasks.get(job_id)
        if task is not None:
            await asyncio.wait([task])

    async def stop(self) -> None:
        """Cancel running jobs and store them as failed (interrupted)."""
        tasks = dict(self._tasks)
        for task in tasks.values():
            task.cancel()
        if tasks:
            await asyncio.wait(tasks.values(), timeout=STOP_TIMEOUT)
            try:
                failed = await asyncio.to_thread(
                    self.store.fail_active_remediations, list(tasks), INTERRUPTED
                )
            except Exception as exc:  # noqa: BLE001 - shutting down; the stale sweep covers it
                log.error("remediation: cannot mark interrupted jobs (%s)", exc.__class__.__name__)
                failed = []
            for doc in failed:
                self._announce(doc)
        self._gauge()

    async def sweep(self, *, at_startup: bool = False) -> list[dict[str, Any]]:
        """Fail jobs that no process is running any more as `interrupted`, and announce them.

        At start-up with a single-writer (SQLite) store every queued or running job belongs to a
        process that is gone. Otherwise (Postgres, or later sweeps) only jobs past their deadline.
        """
        everything = at_startup and self.store.single_writer
        swept: list[dict[str, Any]] = await asyncio.to_thread(
            self.store.sweep_remediations, stale_before=None if everything else self._stale_before()
        )
        for doc in swept:
            log.warning("remediation %s: no process is running it, marked failed (interrupted)", doc["id"])
            self._announce(doc)
        return swept

    def prune(self, retention_days: int) -> tuple[int, int]:
        """(provider calls, finished jobs) removed past `audit.retentionDays`. Blocking."""
        return (
            self.store.prune_provider_calls(retention_days),
            self.store.prune_remediations(retention_days),
        )
