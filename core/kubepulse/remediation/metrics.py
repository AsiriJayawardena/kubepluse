"""Remediation, incident-analysis and fix metrics, `kubepulse_core_*` (AGENTS.md rule 24; api.md
"Incident analyses" and "Fixes"). Labels carry no names or content."""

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
SECOND_TRIES: Final = Counter(
    "kubepulse_core_remediation_second_tries_total",
    "Second tries of remediation jobs, after a check stopped the first patch: valid, invalid, "
    "insufficient_context, no_answer (the first answer stays), no_time (not asked).",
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
ANALYSIS_JOBS: Final = Gauge(
    "kubepulse_core_analysis_jobs_active",
    "Incident analysis jobs queued or running on this replica.",
)
ANALYSIS_RESULTS: Final = Counter(
    "kubepulse_core_analysis_jobs_total",
    "Finished incident analysis jobs: ok, insufficient_context, rejected (the answer failed the schema "
    "or citation check), failed (no usable answer).",
    ["result"],
)
ANALYSIS_SECONDS: Final = Histogram(
    "kubepulse_core_analysis_seconds",
    "Duration of incident analysis jobs, from running to the end (provider calls and checks).",
    buckets=(0.5, 1, 2.5, 5, 10, 20, 30, 60, 120, 300, 600),
)
ANALYSIS_TOKENS: Final = Counter(
    "kubepulse_core_analysis_tokens_total",
    "Tokens of incident analysis provider calls, from the provider's usage: in (prompt), out (answer).",
    ["direction"],
)
ANALYSIS_COST: Final = Counter(
    "kubepulse_core_analysis_cost_usd_total",
    "Cost of incident analysis provider calls in US dollars; stays 0 until a price table exists.",
)
FIXES: Final = Counter(
    "kubepulse_core_fixes_total",
    "Fixes that ended, and undos that failed, by state (data-formats section 11).",
    ["state"],
)
FIX_CHOICES: Final = Counter(
    "kubepulse_core_fix_choice_total",
    "Fixes with a pick: by the model, or by the fixed order of the rules.",
    ["by"],
)
FIX_CHOICE_SECONDS: Final = Histogram(
    "kubepulse_core_fix_choice_seconds",
    "How long a model took to pick a fix, all its requests together.",
    buckets=(1, 2.5, 5, 10, 20, 30, 60, 120, 180, 300, 600),
)
PULL_REQUESTS: Final = Counter(
    "kubepulse_core_pull_requests_total",
    "Pull-request requests by result: created, adopted (found on its branch), refused, failed.",
    ["result"],
)
GIT_REQUESTS: Final = Counter(
    "kubepulse_core_git_requests_total",
    "HTTP requests to the Git host by call (get_file, open_pull_request, ...) and outcome.",
    ["provider", "call", "outcome"],
)
