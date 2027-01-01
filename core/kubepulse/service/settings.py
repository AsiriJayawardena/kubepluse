"""Core configuration (docs/specs/config.md), loaded from the YAML file the chart renders.

The chart renders the complete Helm values tree into `/etc/kubepulse/config.yaml`
(`charts/kubepulse/templates/core-configmap.yaml`). Every model here forbids unknown keys, so a typo
or a key from a newer chart stops core at start-up instead of being ignored (config.md, Rules).
Keys keep the spec's camelCase in YAML; the Python attributes are snake_case.

Credentials never appear here: `*Secret` keys hold Secret *names*, and core reads the mounted files.
This is a plain pydantic model, not pydantic-settings: configuration comes only from the file, so
no environment variable can silently override a value.
"""

from __future__ import annotations

import ipaddress
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from pydantic.alias_generators import to_camel

from kubepulse.snapshot.formats import EXCLUDED_PLURALS_ANY_GROUP


class ConfigError(Exception):
    """The configuration file cannot be read or does not match docs/specs/config.md."""


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", alias_generator=to_camel, populate_by_name=True, frozen=True)


Quantity = str | int | float


class Resources(_Model):
    """Requests = limits, except where `cpuLimit` or `memoryLimit` sets another limit (config.md)."""

    cpu: Quantity = "100m"
    memory: Quantity = "128Mi"
    cpu_limit: Quantity | None = None
    memory_limit: Quantity | None = None


# ---------------------------------------------------------------- global


class ImagePullSecretRef(_Model):
    name: str


class GlobalConfig(_Model):
    cluster_name: str = ""
    image_registry: str = "ghcr.io/kubepulse"
    image_pull_secrets: list[str | ImagePullSecretRef] = Field(default_factory=list)


# ---------------------------------------------------------------- agent and canary


class PriorityClassConfig(_Model):
    create: bool = True
    name: str = "kubepulse-agent-critical"
    value: int = 1000000


class FactsConfig(_Model):
    interval_minutes: int = Field(default=10, ge=1)
    read_kubelet_config: bool = True
    read_static_pods: bool = True


class CrossNodeProbe(_Model):
    enabled: bool = True
    interval_seconds: int = Field(default=15, ge=1)
    timeout_ms: int = Field(default=2000, ge=1)


class DnsProbe(_Model):
    enabled: bool = True
    names: list[str] = Field(default_factory=lambda: ["kubernetes.default.svc.cluster.local"])


class LargePayloadProbe(_Model):
    enabled: bool = True
    bytes: int = Field(default=65536, ge=1)


class ProbesConfig(_Model):
    cross_node: CrossNodeProbe = Field(default_factory=CrossNodeProbe)
    dns: DnsProbe = Field(default_factory=DnsProbe)
    large_payload: LargePayloadProbe = Field(default_factory=LargePayloadProbe)


LogRedaction = Literal["ips", "hostnames", "uuids", "numbers", "emails", "tokens"]
RuntimeMode = Literal["step", "cohort", "baseline"]
MaskKind = Literal["ips", "hostnames", "uuids", "emails", "tokens", "namespaces", "labels"]


def _default_log_redaction() -> list[LogRedaction]:
    return ["ips", "hostnames", "uuids", "numbers", "emails", "tokens"]


def _default_modes() -> list[RuntimeMode]:
    return ["step", "cohort", "baseline"]


def _default_masks() -> list[MaskKind]:
    return ["ips", "hostnames", "tokens"]


class LogTemplatesConfig(_Model):
    enabled: bool = False
    paths: list[str] = Field(default_factory=lambda: ["/var/log/pods"])
    max_templates_per_container: int = Field(default=500, ge=1)
    similarity_threshold: float = Field(default=0.5, ge=0, le=1)
    depth: int = Field(default=4, ge=1)
    redact: list[LogRedaction] = Field(default_factory=_default_log_redaction)
    max_lines_per_second: int = Field(default=1000, ge=1, le=1_000_000)
    max_open_files: int = Field(default=256, ge=1, le=4096)


class LargeClusterConfig(_Model):
    """agent.largeCluster (config.md; agent-protocol.md "Large-cluster mode"). The agent reads it."""

    mode: Literal["auto", "on", "off"] = "auto"
    auto_threshold_nodes: int = Field(default=500, ge=10, le=100_000)
    max_lease_writes_per_second: int = Field(default=100, ge=1, le=10_000)
    same_zone_peers: int = Field(default=16, ge=1, le=256)
    cross_zone_peers: int = Field(default=16, ge=1, le=256)


class OtelcolConfig(_Model):
    enabled: bool = True
    image: str = ""
    queue_dir: str = "/var/lib/kubepulse/otel-queue"
    queue_size_mi_b: int = Field(default=256, ge=1, alias="queueSizeMiB")
    # A limit far above the request: the otelcol-contrib binary's pages count against it
    # (agent-protocol.md, "Lifecycle and budgets").
    resources: Resources = Field(
        default_factory=lambda: Resources(cpu="100m", memory="256Mi", cpu_limit="500m", memory_limit="512Mi")
    )


class AgentConfig(_Model):
    enabled: bool = True
    host_network: bool = True
    tolerate_control_plane: bool = True
    priority_class: PriorityClassConfig = Field(default_factory=PriorityClassConfig)
    resources: Resources = Field(default_factory=Resources)
    heartbeat_seconds: int = Field(default=10, ge=1)
    report_seconds: int = Field(default=60, ge=1)
    facts: FactsConfig = Field(default_factory=FactsConfig)
    probes: ProbesConfig = Field(default_factory=ProbesConfig)
    log_templates: LogTemplatesConfig = Field(default_factory=LogTemplatesConfig)
    large_cluster: LargeClusterConfig = Field(default_factory=LargeClusterConfig)
    otelcol: OtelcolConfig = Field(default_factory=OtelcolConfig)


class CanaryConfig(_Model):
    enabled: bool = True
    image: str = ""
    port: int = Field(default=8080, ge=1, le=65535)
    peers_token_secret: str = ""
    headless_service: bool = False
    resources: Resources = Field(default_factory=lambda: Resources(cpu="10m", memory="16Mi", cpu_limit="50m"))


# ---------------------------------------------------------------- collection


class VictoriaMetricsConfig(_Model):
    retention: str = "15d"
    storage: Quantity = "20Gi"
    resources: Resources = Field(default_factory=lambda: Resources(cpu="250m", memory="512Mi"))


class KubeStateMetricsConfig(_Model):
    enabled: bool = True


class BundledCollection(_Model):
    victoriametrics: VictoriaMetricsConfig = Field(default_factory=VictoriaMetricsConfig)
    kube_state_metrics: KubeStateMetricsConfig = Field(default_factory=KubeStateMetricsConfig)


class EventsConfig(_Model):
    retention_days: int = Field(default=30, ge=1)


class AddressConfig(_Model):
    """How core reaches an endpoint when cluster DNS fails: `collection.storeAddress` for
    `prometheusUrl` (config.md, "Reaching the metrics store") and `remediation.provider.address` for
    the provider's `baseUrl` ("Reaching the model provider")."""

    mode: Literal["auto", "dns"] = "auto"
    max_stale_minutes: int = Field(default=30, ge=1, le=1440)


class CollectionConfig(_Model):
    mode: Literal["bundled", "existing-prometheus"] = "bundled"
    prometheus_url: str = ""
    remote_write_url: str = ""
    bundled: BundledCollection = Field(default_factory=BundledCollection)
    events: EventsConfig = Field(default_factory=EventsConfig)
    store_address: AddressConfig = Field(default_factory=AddressConfig)


# ---------------------------------------------------------------- core

DEFAULT_EXCLUDED_RESOURCES = (
    "secrets",
    "events",
    "leases.coordination.k8s.io",
    "endpoints",
    "endpointslices.discovery.k8s.io",
    "controllerrevisions.apps",
)


class SqliteStorage(_Model):
    size: Quantity = "5Gi"
    storage_class: str = ""


class PostgresStorage(_Model):
    dsn_secret: str = ""


class StorageConfig(_Model):
    type: Literal["sqlite", "postgres"] = "sqlite"
    sqlite: SqliteStorage = Field(default_factory=SqliteStorage)
    postgres: PostgresStorage = Field(default_factory=PostgresStorage)


class SnapshotsConfig(_Model):
    interval_minutes: int = Field(default=60, ge=0)  # 0 = no scheduled snapshots
    keep: int = Field(default=48, ge=1)
    include_helm_releases: bool = False


class WatchConfig(_Model):
    exclude_resources: list[str] = Field(default_factory=lambda: list(DEFAULT_EXCLUDED_RESOURCES))


class ChangesConfig(_Model):
    enabled: bool = True
    retention_days: int = Field(default=30, ge=1)
    ignore_annotations: list[str] = Field(default_factory=lambda: ["deployment.kubernetes.io/revision"])
    controller_managers: list[str] = Field(
        default_factory=lambda: ["kube-controller-manager", "kube-scheduler", "kubelet"]
    )


class CoreLargeClusterConfig(_Model):
    """core.largeCluster (config.md, "Large-cluster mode (core)"): core's own mode, not the agent's."""

    mode: Literal["auto", "on", "off"] = "auto"
    auto_threshold_nodes: int = Field(default=500, ge=10, le=100_000)
    sample_nodes: int = Field(default=128, ge=16, le=2048)


class CoreConfig(_Model):
    replicas: int = Field(default=1, ge=1)
    host_network: bool = False
    resources: Resources = Field(default_factory=lambda: Resources(cpu="500m", memory="1Gi", cpu_limit="2"))
    storage: StorageConfig = Field(default_factory=StorageConfig)
    snapshots: SnapshotsConfig = Field(default_factory=SnapshotsConfig)
    watch: WatchConfig = Field(default_factory=WatchConfig)
    changes: ChangesConfig = Field(default_factory=ChangesConfig)
    large_cluster: CoreLargeClusterConfig = Field(default_factory=CoreLargeClusterConfig)


DEFAULT_HUMAN_MANAGERS: tuple[str, ...] = ("kubectl*", "k9s", "Lens", "OpenLens", "kubernetes-dashboard")


class MaintenanceConfig(_Model):
    """`incidents.maintenance` (data-formats §9, "Planned maintenance"): a positive list of the field
    managers of human-operated tools (globs, case-insensitive), so an unlisted automation's cordon
    fails safe to a full-severity incident, and the oldest cordon that still counts."""

    human_managers: list[str] = Field(default_factory=lambda: list(DEFAULT_HUMAN_MANAGERS))
    max_age_hours: int = Field(default=24, ge=1, le=8760)


class IncidentsConfig(_Model):
    enabled: bool = True
    open_after_seconds: int = Field(default=120, ge=0)
    resolve_after_minutes: int = Field(default=10, ge=0)
    change_lookback_minutes: int = Field(default=30, ge=0)
    explain: Literal["off", "on_demand", "auto"] = "on_demand"
    retention_days: int = Field(default=30, ge=1)  # resolved incidents, after resolved_at
    maintenance: MaintenanceConfig = Field(default_factory=MaintenanceConfig)


# ---------------------------------------------------------------- intelligence


class KbGitSource(_Model):
    url: str = ""
    ref: str = ""


class KbSourceConfig(_Model):
    source: Literal["bundled", "configMap", "git"] = "bundled"
    config_map: str = ""
    git: KbGitSource = Field(default_factory=KbGitSource)


class PreChangeConfig(_Model):
    enabled: bool = True
    target_version: str = ""
    schedule: str = "0 */6 * * *"
    include_readiness: bool = True
    kb: KbSourceConfig = Field(default_factory=KbSourceConfig)


class DetectorConfig(_Model):
    name: str
    enabled: bool = True
    params: dict[str, str | int | float | bool] = Field(default_factory=dict)
    model_path: str | None = None
    device: Literal["cpu", "cuda"] | None = None


def _default_detectors() -> list[DetectorConfig]:
    # `params` stays a free-form map here: kubepulse.runtime.registry checks each detector's keys
    # (config.md, "Runtime detectors").
    return [
        DetectorConfig(name="rules"),
        DetectorConfig(
            name="holt-winters",
            params={
                "seasonal_periods": 1440,
                "trend": False,
                "min_history_minutes": 120,
                "history_hours": 72,
                "refit_minutes": 60,
            },
        ),
        DetectorConfig(name="isolation-forest", params={"contamination": 0.01}),
        DetectorConfig(name="toto", model_path="/models/toto", device="cpu", enabled=False),
        DetectorConfig(name="chronos", model_path="/models/chronos", device="cpu", enabled=False),
    ]


class Thresholds(_Model):
    investigate: float = Field(default=0.6, ge=0, le=1)
    pause: float = Field(default=0.8, ge=0, le=1)


class Hysteresis(_Model):
    raise_windows: int = Field(default=2, ge=1)
    clear_windows: int = Field(default=5, ge=1)


class ModeWeights(_Model):
    """How much each mode's tied detections count toward a rollout's risk (data-formats §5)."""

    step: float = Field(default=1.0, ge=0, le=1)
    cohort: float = Field(default=1.0, ge=0, le=1)
    baseline: float = Field(default=0.75, ge=0, le=1)


class RolloutConfig(_Model):
    """`intelligence.runtime.rollout`: rollout context, step and cohort modes (config.md)."""

    end_grace_minutes: int = Field(default=10, ge=0)
    upgrade_grace_seconds: int = Field(default=180, ge=0)
    max_upgrade_mask_minutes: int = Field(default=10, ge=1)
    pre_windows: int = Field(default=30, ge=5)
    step_horizon_windows: int = Field(default=15, ge=2)
    cohort_post_windows: int = Field(default=5, ge=1)
    permutations: int = Field(default=1000, ge=10, le=100000)
    alpha: float = Field(default=0.05, gt=0, lt=1)
    weights: ModeWeights = Field(default_factory=ModeWeights)


class BackfillConfig(_Model):
    """`intelligence.runtime.backfill` (config.md, "The evaluation loop"; data-formats §5 "Late
    windows"): skipped windows kept for a late score once the metrics store answers again."""

    max_minutes: int = Field(default=30, ge=0, le=1440)  # 0 = never score late
    max_windows: int = Field(default=30, ge=1, le=1440)


class RuntimeConfig(_Model):
    enabled: bool = True
    auto_detect: bool = True
    modes: list[RuntimeMode] = Field(default_factory=_default_modes)
    window_seconds: int = Field(default=60, ge=1)
    detectors: list[DetectorConfig] = Field(default_factory=_default_detectors)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    hysteresis: Hysteresis = Field(default_factory=Hysteresis)
    rollout: RolloutConfig = Field(default_factory=RolloutConfig)
    backfill: BackfillConfig = Field(default_factory=BackfillConfig)
    # data-formats §5 "NodeReport fallback": probe features from the NodeReports while the store has none.
    node_report_fallback: bool = True
    detection_retention_days: int = Field(default=14, ge=1)


class IntelligenceConfig(_Model):
    pre_change: PreChangeConfig = Field(default_factory=PreChangeConfig)
    runtime: RuntimeConfig = Field(default_factory=RuntimeConfig)


# ---------------------------------------------------------------- remediation


class ProviderConfig(_Model):
    """`remediation.provider`. One provider type: `openai-compatible` (local or hosted `baseUrl`).

    The API key is never here: `apiKeySecret` names the Secret the chart mounts as a file
    (`kubepulse serve --llm-api-key-file`, config.md "Runtime options").
    """

    type: Literal["openai-compatible"] = "openai-compatible"
    base_url: str = Field(default="http://ollama.kubepulse-system.svc:11434/v1", pattern=r"^https?://")
    model: str = Field(default="local-model-name", min_length=1)
    api_key_secret: str = ""
    temperature: float = Field(default=0.2, ge=0, le=2)
    max_tokens: int = Field(default=1500, ge=1)
    seed: int | None = None
    timeout_seconds: int = Field(default=120, ge=1, le=3600)
    address: AddressConfig = Field(default_factory=AddressConfig)

    @model_validator(mode="after")
    def _key_only_over_tls(self) -> ProviderConfig:
        # The messages never echo the URL (configuration errors reach logs).
        cleartext = self.base_url.lower().startswith("http://")
        if self.api_key_secret and cleartext and not is_cluster_local(self.base_url):
            raise ValueError(
                "apiKeySecret needs an https baseUrl: over plain http the key would cross the network "
                "in cleartext (http is allowed only for cluster-local hosts: *.svc, *.svc.cluster.local, "
                "localhost or a private IP)"
            )
        return self


class ReleaseNotesConfig(_Model):
    enabled: bool = True
    source: str = "bundled"


class GroundingConfig(_Model):
    release_notes: ReleaseNotesConfig = Field(default_factory=ReleaseNotesConfig)
    max_context_tokens: int = Field(default=6000, ge=1)
    log_patterns: bool = False  # read it as `Settings.log_patterns`


class SuggestConfig(_Model):
    """What happens when a check stops the patch that a model wrote (data-formats section 6, "Second try").
    `plain` exists for `kubepulse remediate` only. Off by default: with the in-cluster model a second try
    repaired nothing (config.md, "The second try")."""

    second_try: Literal["reason", "off"] = "off"


class PolicyConfig(_Model):
    engine: Literal["none", "kyverno", "conftest"] = "none"
    policies: list[str] = Field(default_factory=list)


class ValidationConfig(_Model):
    kubeconform: bool = True
    dry_run: bool = False
    policy: PolicyConfig = Field(default_factory=PolicyConfig)


class PathMappingMatch(_Model):
    kind: str | None = None
    namespace: str | None = None
    name_regex: str | None = Field(default=None, alias="name_regex")


class PathMapping(_Model):
    match: PathMappingMatch
    path: str


class GitopsConfig(_Model):
    provider: Literal["github", "gitlab"] = "github"
    repo: str = ""
    base_branch: str = "main"
    token_secret: str = ""
    path_mapping: list[PathMapping] = Field(default_factory=list)


class RedactionConfig(_Model):
    enabled: bool = True
    mask: list[MaskKind] = Field(default_factory=_default_masks)


class LimitsConfig(_Model):
    concurrent_jobs: int = Field(default=4, ge=1)
    per_finding: int = Field(default=1, ge=1)


# The actions of data-formats section 11, in its order.
FixAction = Literal[
    "rollback_change",
    "previous_revision",
    "restart_workload",
    "raise_memory_limit",
    "accept_new_label",
    "add_toleration",
    "scale_out",
    "relax_pdb",
]


class FixObject(_Model):
    """One object outside the listed namespaces that may be changed. `str()` gives it in the form of the
    fixer's flag `--allow-object`."""

    api_version: str = Field(min_length=1)
    kind: str = Field(min_length=1)
    namespace: str = ""  # empty for a cluster-scoped object
    name: str = Field(min_length=1)
    resource: str = ""  # the plural name, for the chart's permissions; core does not use it

    def __str__(self) -> str:
        return f"{self.api_version}/{self.kind}/{self.namespace}/{self.name}"


class FixConfig(_Model):
    """`remediation.fix`: changes that a person approves (ADR-0011).

    What may be changed is decided by the chart (permissions, admission policies) and by the fixer's own
    flags. Here it only tells core what it can offer. `paused` is the one runtime override.
    """

    enabled: bool = False
    namespaces: list[str] = Field(default_factory=list)
    objects: list[FixObject] = Field(default_factory=list)
    actions: list[FixAction] = Field(default_factory=list)  # empty: all of them
    model: bool = True
    max_per_hour: int = Field(default=4, ge=1, le=20)
    approval_ttl_minutes: int = Field(default=60, ge=5, le=1440)
    paused: bool = False


class RemediationConfig(_Model):
    mode: Literal["none", "advise", "pull-request"] = "advise"
    provider: ProviderConfig = Field(default_factory=ProviderConfig)
    grounding: GroundingConfig = Field(default_factory=GroundingConfig)
    suggest: SuggestConfig = Field(default_factory=SuggestConfig)
    validation: ValidationConfig = Field(default_factory=ValidationConfig)
    gitops: GitopsConfig = Field(default_factory=GitopsConfig)
    fix: FixConfig = Field(default_factory=FixConfig)
    redaction: RedactionConfig = Field(default_factory=RedactionConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)

    @model_validator(mode="after")
    def _redaction_off_only_in_cluster(self) -> RemediationConfig:
        if not self.redaction.enabled and not is_cluster_local(self.provider.base_url):
            raise ValueError(
                "redaction.enabled: false is allowed only when the provider is cluster-local "
                "(*.svc, *.svc.cluster.local, localhost or a private IP): prompts would leave the "
                "cluster unmasked"
            )
        return self


# Host names that resolve inside the cluster, and the address ranges a pod reaches without leaving
# the cluster's network. Custom cluster domains: use the `<service>.<namespace>.svc` form or an IP.
CLUSTER_LOCAL_SUFFIXES = (".svc", ".svc.cluster.local")
_INTERNAL_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8", "::1/128", "fc00::/7")
)


def is_cluster_local(url: str) -> bool:
    """Whether `url` names a host inside the cluster: `*.svc`, `*.svc.cluster.local`, `localhost`
    (a sidecar), or a loopback or private (RFC 1918, IPv6 ULA) address."""
    host = (urlsplit(url.strip()).hostname or "").lower().rstrip(".")
    if not host:
        return False
    if host == "localhost" or host.endswith(CLUSTER_LOCAL_SUFFIXES):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(address in network for network in _INTERNAL_NETWORKS)


# ---------------------------------------------------------------- dashboard, audit, security


class IngressTls(_Model):
    hosts: list[str] = Field(default_factory=list)
    secret_name: str = ""


class IngressConfig(_Model):
    enabled: bool = False
    class_name: str = ""
    host: str = ""
    tls: list[IngressTls] = Field(default_factory=list)


class OidcConfig(_Model):
    allowed_groups: list[str] = Field(default_factory=list)


AuthMode = Literal["none", "token", "oidc"]


class AuthConfig(_Model):
    mode: AuthMode = "none"
    token_secret: str = ""
    oidc: OidcConfig = Field(default_factory=OidcConfig)


class DashboardConfig(_Model):
    enabled: bool = True
    ingress: IngressConfig = Field(default_factory=IngressConfig)
    auth: AuthConfig = Field(default_factory=AuthConfig)


class AuditConfig(_Model):
    enabled: bool = True
    retention_days: int = Field(default=90, ge=1)


class SecurityConfig(_Model):
    network_policies: bool = True
    admission_policy: bool = True


# ---------------------------------------------------------------- root


class Settings(_Model):
    """The whole configuration tree (docs/specs/config.md)."""

    global_: GlobalConfig = Field(default_factory=GlobalConfig, alias="global")
    agent: AgentConfig = Field(default_factory=AgentConfig)
    canary: CanaryConfig = Field(default_factory=CanaryConfig)
    collection: CollectionConfig = Field(default_factory=CollectionConfig)
    core: CoreConfig = Field(default_factory=CoreConfig)
    incidents: IncidentsConfig = Field(default_factory=IncidentsConfig)
    intelligence: IntelligenceConfig = Field(default_factory=IntelligenceConfig)
    remediation: RemediationConfig = Field(default_factory=RemediationConfig)
    dashboard: DashboardConfig = Field(default_factory=DashboardConfig)
    audit: AuditConfig = Field(default_factory=AuditConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)

    @property
    def log_patterns(self) -> bool:
        """Whether log patterns go into the questions to a model (ADR-0014): the switch is on and the agents
        read logs. Whoever turns the agents' part off also stops the sending of what was stored before."""
        return self.remediation.grounding.log_patterns and self._agents_read_logs

    @property
    def log_patterns_without_logs(self) -> bool:
        """The switch is on and has no effect. Core says so when it starts."""
        return self.remediation.grounding.log_patterns and not self._agents_read_logs

    @property
    def _agents_read_logs(self) -> bool:
        return self.agent.enabled and self.agent.log_templates.enabled

    def excluded_resources(self) -> frozenset[str]:
        """`core.watch.excludeResources` plus the plurals that are excluded in code whatever the config."""
        return frozenset(r.strip().lower() for r in self.core.watch.exclude_resources) | frozenset(
            EXCLUDED_PLURALS_ANY_GROUP
        )


def _describe(exc: ValidationError) -> str:
    parts = []
    for error in exc.errors(include_url=False, include_input=False):
        location = ".".join(str(p) for p in error["loc"]) or "<root>"
        parts.append(f"{location}: {error['msg']}")
    return "; ".join(parts)


def parse_settings(data: Any) -> Settings:
    """Validate a parsed YAML document. `None` (an empty file) means all defaults."""
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError("the configuration must be a YAML mapping")
    try:
        return Settings.model_validate(data)
    except ValidationError as exc:
        # include_input=False: values (which may be URLs or names) never reach logs or errors.
        raise ConfigError(f"invalid configuration: {_describe(exc)}") from None


def load_settings(path: str | Path) -> Settings:
    """Load and validate the config file. Raises ConfigError on any problem."""
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read configuration {file}: {exc.strerror or exc}") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"configuration {file} is not valid YAML ({exc.__class__.__name__})") from None
    return parse_settings(data)
