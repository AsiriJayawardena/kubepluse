"""Core's own metrics, `kubepulse_core_*`, served on :8081/metrics (AGENTS.md rule 24).

Defined once at import on the default registry. Labels never carry object names or content: only
resource names (`pods`, `bgppeers.crd.projectcalico.org`), verbs, codes and controller names.
"""

from __future__ import annotations

from typing import Final

from prometheus_client import Counter, Gauge, Histogram

INFORMER_EVENTS: Final = Counter(
    "kubepulse_core_informer_events_total",
    "Watch and list events applied to the cluster cache.",
    ["resource", "type"],
)
INFORMER_SYNCED: Final = Gauge(
    "kubepulse_core_informer_synced",
    "1 when the informer for a resource finished its initial list (or ended with a recorded warning).",
    ["resource"],
)
INFORMER_RELISTS: Final = Counter(
    "kubepulse_core_informer_relists_total",
    "Relists after a watch ended with 410 Gone or an error.",
    ["resource", "reason"],
)
INFORMER_COUNT: Final = Gauge(
    "kubepulse_core_informers",
    "Informers by state.",
    ["state"],
)
KUBE_REQUESTS: Final = Counter(
    "kubepulse_core_kube_requests_total",
    "Requests to the Kubernetes API server.",
    ["verb", "code"],
)
KUBE_REQUEST_SECONDS: Final = Histogram(
    "kubepulse_core_kube_request_seconds",
    "Latency of Kubernetes API requests (time to response headers for watches).",
    ["verb"],
)
RECONCILE_SECONDS: Final = Histogram(
    "kubepulse_core_reconcile_seconds",
    "Controller reconcile duration.",
    ["controller"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120),
)
RECONCILE_TOTAL: Final = Counter(
    "kubepulse_core_reconcile_total",
    "Controller reconciles by result.",
    ["controller", "result"],
)
MAP_BUILD_SECONDS: Final = Histogram(
    "kubepulse_core_map_build_seconds",
    "How long one build of the cluster map took (GET /map).",
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)
LEADER: Final = Gauge("kubepulse_core_leader", "1 when this replica holds the leader Lease.")
STORE_SECONDS: Final = Histogram(
    "kubepulse_core_store_seconds",
    "Findings-store operation duration.",
    ["op"],
)
SNAPSHOTS: Final = Counter(
    "kubepulse_core_snapshots_total",
    "Snapshots taken from the cluster cache.",
    ["trigger", "result"],
)
SSE_SUBSCRIBERS: Final = Gauge("kubepulse_core_sse_subscribers", "Connected SSE clients.")
SSE_EVENTS: Final = Counter("kubepulse_core_sse_events_total", "Events published to SSE clients.", ["type"])
AGENTS: Final = Gauge("kubepulse_core_agents", "Nodes by agent heartbeat state.", ["state"])
CHANGES_RECORDED: Final = Counter(
    "kubepulse_core_changes_recorded_total",
    "Change records written to the store by the leader (duplicates of stored records excluded).",
    ["op", "actor"],
)
CHANGE_BUFFER: Final = Gauge(
    "kubepulse_core_change_buffer",
    "Change records built and not yet written (followers keep a short window for a leader change).",
)
CHANGE_ERRORS: Final = Counter(
    "kubepulse_core_change_errors_total",
    "Change-journal failures: build (an event could not be turned into a record), store (a batch "
    "write failed and is retried) and overflow (records dropped because the buffer was full).",
    ["stage"],
)
PROMQL_REQUESTS: Final = Counter(
    "kubepulse_core_promql_requests_total",
    "Requests to the metrics store, by operation (query, query_range) and result (ok, error).",
    ["op", "result"],
)
PROMQL_ERRORS: Final = Counter(
    "kubepulse_core_promql_errors_total",
    "Failed metrics-store requests (each attempt) by operation and kind "
    "(unavailable, timeout, bad_response, query, too_large).",
    ["op", "kind"],
)
PROMQL_REQUEST_SECONDS: Final = Histogram(
    "kubepulse_core_promql_request_seconds",
    "Latency of one metrics-store request attempt.",
    ["op"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)
METRICS_STORE_UP: Final = Gauge(
    "kubepulse_core_metrics_store_up",
    "1 when the last metrics-store check succeeded (unset when not configured).",
)
METRICS_STORE_ADDRESS: Final = Gauge(
    "kubepulse_core_metrics_store_address",
    "How the last metrics-store request was addressed (service/storeaddress.py): 1 for its mode "
    "(service, dns, dns_cached, address), 0 for the others.",
    ["mode"],
)
METRICS_STORE_DNS_FAILURES: Final = Counter(
    "kubepulse_core_metrics_store_dns_failures_total",
    "Failed DNS resolutions of the metrics store's host name.",
)
PROVIDER_ADDRESS: Final = Gauge(
    "kubepulse_core_provider_address",
    "How the last request to the model provider was addressed (service/provideraddress.py): 1 for its "
    "mode (service, dns, dns_cached, address), 0 for the others.",
    ["mode"],
)
FEATURE_AVAILABLE: Final = Gauge(
    "kubepulse_core_feature_available",
    "1 when the feature's series have data in the metrics store, 0 when missing "
    "(feature-availability check).",
    ["feature"],
)
_STALL_BUCKETS: Final = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)
EVENT_LOOP_LAG: Final = Histogram(
    "kubepulse_core_event_loop_lag_seconds",
    "How late the event loop ran a timer it had scheduled (service/loopwatch.py). Seconds here "
    "are seconds in which /healthz, /readyz and every API request waited.",
    buckets=_STALL_BUCKETS,
)
EVENT_LOOP_STALLS: Final = Counter(
    "kubepulse_core_event_loop_stalls_total",
    "Times the event loop was blocked longer than the stall threshold (the watchdog logs where).",
)
GC_PAUSE: Final = Histogram(
    "kubepulse_core_gc_pause_seconds",
    "Duration of Python cyclic garbage collections, which hold the GIL and so pause every thread.",
    ["generation"],
    buckets=_STALL_BUCKETS,
)
LOG_DROPPED: Final = Counter(
    "kubepulse_core_log_records_dropped_total",
    "Log records dropped because the log writer fell behind (stderr blocked); logging never blocks.",
)

# Runtime detection loop (service/detections.py).
DETECTOR_WINDOWS: Final = Counter(
    "kubepulse_core_detector_windows_total",
    "Evaluation windows by result: ok, late (a skipped window scored after the store came back), "
    "skipped_metrics_store (the store was unreachable) or error.",
    ["result"],
)
FEATURE_FALLBACK: Final = Counter(
    "kubepulse_core_feature_fallback_total",
    "Feature values a scored window took at its own end from another source than the metrics store "
    "(source=nodereport: data-formats §5, NodeReport fallback), one per node.",
    ["feature", "source"],
)
LATE_WINDOWS_DROPPED: Final = Counter(
    "kubepulse_core_detector_late_windows_dropped_total",
    "Skipped windows given up without a late score: too_old (past backfill.maxMinutes), capped "
    "(over backfill.maxWindows) or error (scoring failed).",
    ["reason"],
)
DETECTIONS: Final = Counter(
    "kubepulse_core_detections_total",
    "Runtime detections newly stored by the leader (re-scored duplicates excluded).",
    ["detector"],
)
_DETECTOR_BUCKETS: Final = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 60, 120)
DETECTOR_FIT_SECONDS: Final = Histogram(
    "kubepulse_core_detector_fit_seconds",
    "Duration of a detector refit, including reading the history from the metrics store.",
    buckets=_DETECTOR_BUCKETS,
)
DETECTOR_EVAL_SECONDS: Final = Histogram(
    "kubepulse_core_detector_eval_seconds",
    "Duration of one evaluation window: reading the recent features and scoring them.",
    buckets=_DETECTOR_BUCKETS,
)

# Rollout tracking (service/rollouts.py). The rollout id label is bounded: only the rollout the
# leader watches has series, and they are removed when it ends.
ROLLOUTS_ACTIVE: Final = Gauge(
    "kubepulse_core_rollouts_active",
    "Rollouts the leader is watching (0 or 1: one rollout at a time).",
)
RECOMMENDATION: Final = Gauge(
    "kubepulse_core_recommendation",
    "1 for the current recommendation of a watched rollout, 0 for the other actions.",
    ["rollout_id", "action"],
)
ROLLOUT_WINDOWS: Final = Counter(
    "kubepulse_core_rollout_windows_total",
    "Windows evaluated with a rollout context, by result: ok, skipped_metrics_store, error, or "
    "not_scored (tracked without a metrics store).",
    ["result"],
)
LARGE_CLUSTER_MODE: Final = Gauge(
    "kubepulse_core_large_cluster_mode",
    "1 while core's large-cluster mode is on (config.md, core.largeCluster), else 0.",
)
CACHE_COMPACTIONS: Final = Counter(
    "kubepulse_core_cache_compactions_total",
    "Passes that trimmed and compacted the objects already cached when large-cluster mode turned on.",
    ["result"],
)
