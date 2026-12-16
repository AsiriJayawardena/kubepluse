"""Remediation metrics, `kubepulse_core_*` (AGENTS.md rule 24). Labels carry no names or content."""

from __future__ import annotations

from typing import Final

from prometheus_client import Counter, Gauge, Histogram

JOBS: Final = Gauge(
    "kubepulse_core_remediation_jobs_active",
    "Remediation jobs queued or running on this replica.",
    ["state"],
)
JOB_RESULTS: Final = Counter(
    "kubepulse_core_remediation_jobs_total",
    "Finished remediation jobs: valid, invalid (validation failed), insufficient_context, failed.",
    ["result"],
)
PROVIDER_REQUESTS: Final = Counter(
    "kubepulse_core_provider_requests_total",
    "HTTP requests to the LLM provider by outcome (ok, http_<status>, timeout, ...).",
    ["provider", "outcome"],
)
PROVIDER_SECONDS: Final = Histogram(
    "kubepulse_core_provider_request_seconds",
    "Latency of LLM provider requests.",
    ["provider"],
    buckets=(0.5, 1, 2.5, 5, 10, 20, 30, 60, 120, 300),
)
