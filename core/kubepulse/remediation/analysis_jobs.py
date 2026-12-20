"""Incident analysis jobs: `POST /incidents/{id}/analysis` runs one in the background (api.md
"Incident analyses"; ADR-0009; data-formats §9 "IncidentAnalysis").

A job is advise-only. Core gathers the incident's evidence from the store and its cluster cache (the
`inputs` callable `CoreService` passes in), builds and redacts the pack, sends it with the
`incident.v1` prompt, checks the answer and every action, and stores the IncidentAnalysis. There is
no code path that applies anything to a cluster: this module holds no cluster client.

It follows the remediation jobs' rules (`jobs.py`):

- **Gates:** `incidents.explain: off` refuses (403 `analysis-disabled`); `remediation.mode: none`
  refuses (403 `remediation-disabled`: no provider for core to call). A cache that has not synced
  refuses (503), so a pack is never built from a partial cache.
- **The same evidence is analysed once.** The pack is built when the request arrives; its hash
  (`pack_sha256`, the prompt's sha256) matched against the incident's earlier analyses in the store
  lets a repeated request reuse one instead of calling the provider again (`Store.start_analysis`).
- **Limits** (`remediation.limits`): per incident (`perFinding`, 409) and in total with remediation
  jobs (`concurrentJobs`, 429), counted in the store under the shared start lock.
- **States, sweeps, deadline, stop:** as remediation jobs; every state change is stored, then
  announced as SSE `analysis.updated` (ids, state and outcome only).
- **Audit:** one ProviderCall record per HTTP request sent (`kind: incident_analysis`), written as
  each request finishes, before the next one is sent (AGENTS.md rule 16). Prompts in the audit are
  the redacted ones.
- **Automatic analyses** (`incidents.explain: auto`): `auto(incident_id)` starts one for an
  incident that has none; refusals are logged, never raised.
- **Logs:** job and incident ids, states and exception classes only; never prompts, answers or keys.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from kubepulse.remediation.credentials import ApiKeyFile
from kubepulse.remediation.incident import (
    AnalysisConfig,
    IncidentPackInputs,
    PreparedAnalysis,
    analysis_document,
    analyze_incident,
    prepare,
)
from kubepulse.remediation.jobs import (
    INTERRUPTED,
    MAX_BACKOFF_SECONDS,
    MAX_RETRIES,
    RETRY_AFTER_SECONDS,
    STOP_TIMEOUT,
    JobRefused,
    default_providers,
    refresh_providers,
)
from kubepulse.remediation.metrics import (
    ANALYSIS_COST,
    ANALYSIS_JOBS,
    ANALYSIS_RESULTS,
    ANALYSIS_SECONDS,
    ANALYSIS_TOKENS,
    PROVIDER_REQUESTS,
    PROVIDER_SECONDS,
)
from kubepulse.remediation.provider import Attempt, LLMProvider
from kubepulse.remediation.validate import ChainConfig
from kubepulse.service.settings import Settings
from kubepulse.snapshot.formats import utc_now
from kubepulse.store.repo import LimitError, Store

log = logging.getLogger(__name__)

AUTO_SEVERITIES: Final = ("high", "critical")
AUDIT_ACTION: Final = "incident.analysis.request"

InputsSource = Callable[[str], IncidentPackInputs | None]


def analysis_config(settings: Settings) -> AnalysisConfig:
    cfg = settings.remediation
    return AnalysisConfig(
        temperature=cfg.provider.temperature,
        max_tokens=cfg.provider.max_tokens,
        seed=cfg.provider.seed,
        max_context_tokens=cfg.grounding.max_context_tokens,
        redaction_enabled=cfg.redaction.enabled,
        mask=tuple(cfg.redaction.mask),
        chain=ChainConfig(
            kubeconform=cfg.validation.kubeconform,
            dry_run=cfg.validation.dry_run,
            policy_engine=cfg.validation.policy.engine,
        ),
    )


def auto_worthy(event_type: str, data: Mapping[str, Any]) -> bool:
    """Whether an incident SSE event asks for an automatic analysis (`incidents.explain: auto`): an
    incident that opens or re-opens at high or critical, or whose severity rises to one of them."""
    if data.get("severity") not in AUTO_SEVERITIES:
        return False
    if event_type == "incident.opened":
        return True
    return event_type == "incident.updated" and "severity" in (data.get("fields") or ())


class AnalysisJobs:
    def __init__(
        self,
        *,
        settings: Settings,
        store: Store,
        inputs: InputsSource,
        publish: Callable[[str, Mapping[str, Any]], None],
        ready: Callable[[], bool] = lambda: True,
        identity: str | None = None,
        providers: dict[str, LLMProvider] | None = None,
        default_provider: str | None = None,
        api_key: ApiKeyFile | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self._inputs = inputs
        self._publish = publish
        self._ready = ready
        self.identity = identity
        self._api_key = api_key or ApiKeyFile(None)
        # Shared with the remediation jobs in core (which rebuild them); own ones are rebuilt here.
        self._own_providers = providers is None
        self.providers: dict[str, LLMProvider] = (
            providers if providers is not None else default_providers(settings, self._api_key)
        )
        self.default_provider = default_provider or settings.remediation.provider.type
        self.config = analysis_config(settings)
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def reconfigure(self, settings: Settings) -> None:
        """Take settings with new runtime overrides (`live` keys: explain, mode, limits, request
        params, grounding budget, masks). Analyses started later use them."""
        self.settings = settings
        self.config = analysis_config(settings)
        if self._own_providers:
            refresh_providers(self.providers, settings, self._api_key)

    # ------------------------------------------------------------ helpers

    @property
    def explain(self) -> str:
        return self.settings.incidents.explain

    def deadline_seconds(self) -> float:
        """How long a job may stay queued or running before it counts as interrupted."""
        timeout = float(self.settings.remediation.provider.timeout_seconds)
        return timeout * (MAX_RETRIES + 2) + MAX_BACKOFF_SECONDS * MAX_RETRIES + 60.0

    def _stale_before(self) -> str:
        return (datetime.now(UTC) - timedelta(seconds=self.deadline_seconds())).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _announce(self, doc: Mapping[str, Any]) -> None:
        self._publish(
            "analysis.updated",
            {
                "id": doc["id"],
                "incident_id": doc["incident_id"],
                "state": doc["state"],
                "outcome": doc.get("outcome") if doc["state"] == "completed" else None,
            },
        )

    def _gauge(self) -> None:
        ANALYSIS_JOBS.set(sum(1 for t in self._tasks.values() if not t.done()))

    def _forget(self, job_id: str) -> Callable[[asyncio.Task[None]], None]:
        def done(_: asyncio.Task[None]) -> None:
            self._tasks.pop(job_id, None)
            self._gauge()

        return done

    async def _update(self, job_id: str, *, announce: bool = True, **values: Any) -> dict[str, Any] | None:
        doc = await asyncio.to_thread(self.store.update_analysis, job_id, **values)
        if doc is not None and announce:
            self._announce(doc)
        return doc

    def prepare(self, incident_id: str) -> PreparedAnalysis | None:
        """The pack and messages for an incident from the store and the cache, or None when the
        store no longer holds it. Blocking: store reads, cache reads and the pack build (CPU)."""
        inputs = self._inputs(incident_id)
        return prepare(inputs, self.config) if inputs is not None else None

    # ------------------------------------------------------------ requests

    async def submit(
        self,
        incident_id: str,
        *,
        provider: str | None,
        actor: str,
        request_id: str | None,
        trigger: str = "request",
    ) -> tuple[dict[str, Any], bool]:
        """Queue and start a job, or answer the one covering the same evidence: (job, reused).
        Raises JobRefused."""
        if self.explain == "off":
            raise JobRefused(
                403, "analysis-disabled", "incident analysis is disabled (incidents.explain is off)"
            )
        if self.settings.remediation.mode == "none":
            raise JobRefused(
                403,
                "remediation-disabled",
                "incident analysis needs the LLM provider, which is off (remediation.mode is none)",
            )
        name = provider or self.default_provider
        if name not in self.providers:
            raise JobRefused(
                400, "invalid-parameter", f"unknown provider; use {', '.join(sorted(self.providers))}"
            )
        incident = await asyncio.to_thread(self.store.get_incident, incident_id)
        if incident is None:
            raise JobRefused(404, "not-found", "incident not found")
        if not self._ready():
            raise JobRefused(
                503,
                "cache-not-synced",
                "the cluster cache is not synced yet; retry shortly",
                headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
            )
        try:
            prepared = await asyncio.to_thread(self.prepare, incident_id)
        except Exception as exc:  # noqa: BLE001 - shown as a problem, logged by class only
            log.warning(
                "incident %s: the evidence pack could not be built (%s)", incident_id, exc.__class__.__name__
            )
            raise JobRefused(500, "pack-failed", "the evidence pack could not be built") from None
        if prepared is None:
            raise JobRefused(404, "not-found", "incident not found")
        chosen = self.providers[name]
        limits = self.settings.remediation.limits
        job_id = f"a_{secrets.token_hex(8)}"
        try:
            doc, swept, reused = await asyncio.to_thread(
                self.store.start_analysis,
                analysis_id=job_id,
                incident_id=incident_id,
                provider=chosen.name,
                model=chosen.model,
                prompt_version=self.config.prompt_version,
                prompt_sha256=prepared.prompt_sha256,
                trigger=trigger,
                requested_by=actor,
                request_id=request_id,
                owner=self.identity,
                pack=prepared.pack.stored(),
                per_incident=limits.per_finding,
                concurrent=limits.concurrent_jobs,
                stale_before=self._stale_before(),
            )
        except LimitError as exc:
            if exc.kind == "per_incident":
                raise JobRefused(
                    409,
                    "analysis-in-progress",
                    "an analysis of this incident is already queued or running",
                    extra={"analysis_id": exc.active[0]},
                ) from None
            raise JobRefused(
                429,
                "too-many-jobs",
                f"{len(exc.active)} remediation and analysis jobs are queued or running "
                "(remediation.limits.concurrentJobs)",
                headers={"Retry-After": str(RETRY_AFTER_SECONDS)},
            ) from None
        for interrupted in swept:
            log.warning("analysis %s: past its deadline, marked failed (interrupted)", interrupted["id"])
            self._announce(interrupted)
        if reused:
            log.info("analysis %s reused for incident %s (same evidence)", doc["id"], incident_id)
            return doc, True
        self._announce(doc)
        task = asyncio.create_task(self._run(job_id, prepared, name), name=f"analysis-{job_id}")
        self._tasks[job_id] = task
        task.add_done_callback(self._forget(job_id))
        self._gauge()
        log.info("analysis %s queued for incident %s (%s)", job_id, incident_id, trigger)
        return doc, False

    async def auto(self, incident_id: str) -> str | None:
        """One automatic analysis (`incidents.explain: auto`) for an incident that has none yet.
        The analysis id, or None when nothing started. Never raises."""
        if self.explain != "auto":
            return None
        try:
            incident = await asyncio.to_thread(self.store.get_incident, incident_id)
            if incident is None or incident.get("analyses"):
                return None
            doc, reused = await self.submit(
                incident_id, provider=None, actor="auto", request_id=None, trigger="auto"
            )
            await asyncio.to_thread(
                self.store.add_audit,
                actor="auto",
                action=AUDIT_ACTION,
                target=f"Incident/{incident_id}",
                detail={"analysis_id": doc["id"], "reused": reused, "provider": doc["provider"]},
            )
            return str(doc["id"])
        except JobRefused as exc:
            log.info("incident %s: automatic analysis refused (%s)", incident_id, exc.problem_type)
        except Exception as exc:  # noqa: BLE001 - an automatic analysis never breaks the controller
            log.warning("incident %s: automatic analysis failed (%s)", incident_id, exc.__class__.__name__)
        return None

    # ------------------------------------------------------------ the job

    def _provider_call(
        self, job_id: str, provider: LLMProvider, prepared: PreparedAnalysis, attempt: Attempt, number: int
    ) -> dict[str, Any]:
        """The data-formats §6 ProviderCall for one attempt (`kind: incident_analysis`)."""
        return {
            "id": f"c_{secrets.token_hex(8)}",
            "ts": attempt.ts,
            "kind": "incident_analysis",
            "provider": provider.name,
            "model": attempt.model or provider.model,
            "params": self.config.params(structured_output=attempt.structured_output, attempt=number),
            "prompt_sha256": prepared.prompt_sha256,
            "prompt_redacted": prepared.prompt_redacted,
            "response": attempt.response,
            "outcome": attempt.outcome,
            "error": attempt.error,
            "latency_ms": attempt.latency_ms,
            "tokens_in": attempt.tokens_in,
            "tokens_out": attempt.tokens_out,
            "cost_usd": None,
            "suggestion_id": None,
            "analysis_id": job_id,
        }

    async def _run(self, job_id: str, prepared: PreparedAnalysis, provider_name: str) -> None:
        provider = self.providers[provider_name]
        incident_id = prepared.pack.incident_id
        started: float | None = None

        async def audit(attempt: Attempt, number: int) -> None:
            # Written before the provider sends anything else: a cancel or a crash later loses
            # nothing. A failure here raises and stops the job, so no unaudited request follows.
            PROVIDER_REQUESTS.labels(provider=provider.name, outcome=attempt.outcome).inc()
            PROVIDER_SECONDS.labels(provider=provider.name).observe(attempt.latency_ms / 1000.0)
            if attempt.tokens_in:
                ANALYSIS_TOKENS.labels(direction="in").inc(attempt.tokens_in)
            if attempt.tokens_out:
                ANALYSIS_TOKENS.labels(direction="out").inc(attempt.tokens_out)
            record = self._provider_call(job_id, provider, prepared, attempt, number)
            if record["cost_usd"]:
                ANALYSIS_COST.inc(record["cost_usd"])
            await asyncio.to_thread(self.store.add_provider_calls, [record])

        try:
            if await self._update(job_id, state="running", started_at=utc_now()) is None:
                log.warning("analysis %s: no longer queued (interrupted); not started", job_id)
                return
            started = time.monotonic()
            outcome = await analyze_incident(prepared, provider, config=self.config, on_attempt=audit)
            checked = outcome.checked
            if checked is None:
                ANALYSIS_RESULTS.labels(result="failed").inc()
                log.warning("analysis %s failed: no usable provider answer or checks", job_id)
                await self._finish(
                    job_id, state="failed", error=outcome.error or "no answer", completed_at=utc_now()
                )
                return
            model = outcome.model or provider.model
            analysis = (
                analysis_document(
                    analysis_id=job_id,
                    incident_id=incident_id,
                    provider=provider.name,
                    model=model,
                    prompt_version=self.config.prompt_version,
                    body=checked.body,
                    created_at=utc_now(),
                )
                if checked.body is not None
                else None
            )
            ANALYSIS_RESULTS.labels(result=checked.outcome).inc()
            # The job keeps the model it asked for (the reuse key); the analysis names the model
            # the server answered with.
            if await self._finish(
                job_id,
                state="completed",
                outcome=checked.outcome,
                analysis=analysis,
                checks=checked.checks,
                completed_at=utc_now(),
            ):
                log.info("analysis %s completed (%s)", job_id, checked.outcome)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a job failure is stored and shown, never lost
            ANALYSIS_RESULTS.labels(result="failed").inc()
            log.warning("analysis %s failed (%s)", job_id, exc.__class__.__name__)
            try:
                await self._finish(
                    job_id,
                    state="failed",
                    error=f"internal error ({exc.__class__.__name__})",
                    completed_at=utc_now(),
                )
            except Exception as store_exc:  # noqa: BLE001 - the stale sweep fails the job later
                log.error("analysis %s: cannot store the failure (%s)", job_id, store_exc.__class__.__name__)
        finally:
            if started is not None:
                ANALYSIS_SECONDS.observe(time.monotonic() - started)

    async def _finish(self, job_id: str, **values: Any) -> bool:
        """Store a job's final state; False (logged) when a sweep already failed it as interrupted."""
        if await self._update(job_id, **values) is None:
            log.warning("analysis %s: already failed as interrupted; its result is not stored", job_id)
            return False
        return True

    # ------------------------------------------------------------ lifecycle

    async def wait(self, job_id: str) -> None:
        """Wait for a job started by this replica (tests)."""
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
                failed = await asyncio.to_thread(self.store.fail_active_analyses, list(tasks), INTERRUPTED)
            except Exception as exc:  # noqa: BLE001 - shutting down; the stale sweep covers it
                log.error("analysis: cannot mark interrupted jobs (%s)", exc.__class__.__name__)
                failed = []
            for doc in failed:
                self._announce(doc)
        self._gauge()

    async def sweep(self, *, at_startup: bool = False) -> list[dict[str, Any]]:
        """Fail analyses no process is running any more as `interrupted`, and announce them (every
        active one at start-up with a single-writer SQLite store; past-deadline ones otherwise)."""
        everything = at_startup and self.store.single_writer
        swept: list[dict[str, Any]] = await asyncio.to_thread(
            self.store.sweep_analyses, stale_before=None if everything else self._stale_before()
        )
        for doc in swept:
            log.warning("analysis %s: no process is running it, marked failed (interrupted)", doc["id"])
            self._announce(doc)
        return swept

    def prune(self, retention_days: int) -> int:
        """Finished analyses removed past `audit.retentionDays`. Blocking."""
        return self.store.prune_analyses(retention_days)
