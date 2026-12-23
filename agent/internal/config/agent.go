package config

import (
	"errors"
	"fmt"
	"log/slog"
	"net/netip"
	"path"
	"strings"
	"time"

	"k8s.io/apimachinery/pkg/labels"
)

// Agent defaults (docs/specs/config.md and docs/specs/agent-protocol.md).
const (
	DefaultPodNamespace     = "kubepulse-agent"
	DefaultHeartbeatSeconds = 10
	DefaultReportSeconds    = 60
	DefaultMetricsAddr      = "127.0.0.1:9469"
	// DefaultHostRoot is where the chart mounts the agent's read-only hostPaths, each at its
	// host path under this root (agent-protocol.md, "Pod layout").
	DefaultHostRoot             = "/host"
	DefaultFactsIntervalMinutes = 10
	// DefaultStateDir is the agent's read-write hostPath (agent-protocol.md, "Pod layout").
	DefaultStateDir = "/var/lib/kubepulse"
	// DefaultCanarySelector selects the canary pods by the chart's labels
	// (charts/kubepulse/templates/canary-daemonset.yaml); the chart adds the release instance.
	DefaultCanarySelector = "app.kubernetes.io/name=kubepulse,app.kubernetes.io/component=canary"
)

// Bounds on the agent's intervals. The report is the heavier write, so it may not run more
// often than the heartbeat.
const (
	MinHeartbeatSeconds = 1
	MaxHeartbeatSeconds = 300
	MinReportSeconds    = 10
	MaxReportSeconds    = 3600
	MinFactsMinutes     = 1
	MaxFactsMinutes     = 1440
)

// leasePrefix names the heartbeat Lease kubepulse-agent-<node> (docs/specs/crds.md).
const leasePrefix = "kubepulse-agent-"

// maxNodeNameLen keeps the Lease name within the 253-character limit for object names.
const maxNodeNameLen = 253 - len(leasePrefix)

// Agent is the validated configuration of kubepulse-agent.
type Agent struct {
	// NodeName is the node this agent runs on.
	NodeName string
	// PodNamespace is the agent's namespace, where it keeps its heartbeat Lease.
	PodNamespace string
	// HeartbeatSeconds is the Lease renewal interval (agent.heartbeatSeconds).
	HeartbeatSeconds int
	// ReportSeconds is the NodeReport update interval (agent.reportSeconds).
	ReportSeconds int
	// MetricsAddr is where /metrics, /healthz and /readyz are served.
	MetricsAddr string
	// HostRoot is the container path under which the host's files are mounted read-only.
	HostRoot string
	// FactsIntervalMinutes is the full NodeFacts collection interval (agent.facts.intervalMinutes).
	FactsIntervalMinutes int
	// FactsReadKubeletConfig enables the kubelet config file and flags (agent.facts.readKubeletConfig).
	FactsReadKubeletConfig bool
	// FactsReadStaticPods enables the static pod manifests (agent.facts.readStaticPods).
	FactsReadStaticPods bool
	// StateDir is the agent's read-write state directory (upgrade-window state and the Drain trees).
	StateDir string
	// CanaryEnabled turns on canary discovery, PUT /peers and the probes (canary.enabled).
	CanaryEnabled bool
	// CanaryPort is the canaries' port (canary.port).
	CanaryPort int
	// CanarySelector is the label selector of the canary pods in PodNamespace.
	CanarySelector string
	// HostIP is this node's IP (downward API status.hostIP). The agent binds its PUT /peers
	// connection to it, because the canary accepts the push only from the node IP when no token
	// is set, and on hostNetwork the kernel would otherwise pick the pod-network gateway address.
	// Required when the canary is enabled and no peers token file is set.
	HostIP netip.Addr
	// PeersTokenFile is the mounted canary.peersTokenSecret; when set, PUT /peers carries it as a
	// bearer token. It is re-read before every request, so a rotated Secret is picked up.
	PeersTokenFile string
	// Probes are the host-network probe settings (agent.probes.crossNode).
	Probes Probes
	// LogTemplates is the log-template mining configuration (agent.logTemplates).
	LogTemplates LogTemplates
	// LargeCluster is the large-cluster mode configuration (agent.largeCluster).
	LargeCluster LargeCluster
	// RemoteWriteAddressFile is the file the store-endpoint init container writes the otelcol
	// remote-write URL to. Set by the chart only with the bundled store and
	// collection.storeAddress.mode auto; empty turns the address metrics off.
	RemoteWriteAddressFile string
	// RemoteWriteService is "<namespace>/<name>" of the store's Service. With it the agent checks
	// every 10 minutes that the Service still matches the address file.
	RemoteWriteService string
	// LogLevel is the minimum level logged.
	LogLevel slog.Level
}

// LoadAgent reads the agent's configuration from src and validates it. It returns
// flag.ErrHelp when the arguments ask for help.
func LoadAgent(src Source) (Agent, error) {
	l := newLoader("kubepulse-agent", src)
	var a Agent
	var level, hostIP string
	l.stringVar(&a.NodeName, "node-name", "NODE_NAME", "",
		"name of this node, from the downward API (spec.nodeName); required")
	l.stringVar(&a.PodNamespace, "pod-namespace", "POD_NAMESPACE", DefaultPodNamespace,
		"namespace of the agent pod, from the downward API (metadata.namespace)")
	l.intVar(&a.HeartbeatSeconds, "heartbeat-seconds", "KUBEPULSE_HEARTBEAT_SECONDS", DefaultHeartbeatSeconds,
		"heartbeat Lease renewal interval in seconds")
	l.intVar(&a.ReportSeconds, "report-seconds", "KUBEPULSE_REPORT_SECONDS", DefaultReportSeconds,
		"NodeReport update interval in seconds")
	l.stringVar(&a.MetricsAddr, "metrics-addr", "KUBEPULSE_METRICS_ADDR", DefaultMetricsAddr,
		"listen address for /metrics, /healthz and /readyz")
	l.stringVar(&a.HostRoot, "host-root", "KUBEPULSE_HOST_ROOT", DefaultHostRoot,
		"container path under which the host's files are mounted read-only")
	l.intVar(&a.FactsIntervalMinutes, "facts-interval-minutes", "KUBEPULSE_FACTS_INTERVAL_MINUTES",
		DefaultFactsIntervalMinutes, "NodeFacts collection interval in minutes")
	l.boolVar(&a.FactsReadKubeletConfig, "facts-read-kubelet-config", "KUBEPULSE_FACTS_READ_KUBELET_CONFIG", true,
		"read the kubelet config file and flags into NodeFacts")
	l.boolVar(&a.FactsReadStaticPods, "facts-read-static-pods", "KUBEPULSE_FACTS_READ_STATIC_PODS", true,
		"read the static pod manifests into NodeFacts")
	l.stringVar(&a.StateDir, "state-dir", "KUBEPULSE_STATE_DIR", DefaultStateDir,
		"read-write directory for the agent's state")
	l.boolVar(&a.CanaryEnabled, "canary-enabled", "KUBEPULSE_CANARY_ENABLED", true,
		"discover the canary pods, send PUT /peers and probe the canaries")
	l.intVar(&a.CanaryPort, "canary-port", "KUBEPULSE_CANARY_PORT", DefaultCanaryPort,
		"port of the canary pods")
	l.stringVar(&a.CanarySelector, "canary-selector", "KUBEPULSE_CANARY_SELECTOR", DefaultCanarySelector,
		"label selector of the canary pods in the pod namespace")
	l.stringVar(&a.PeersTokenFile, "peers-token-file", "KUBEPULSE_PEERS_TOKEN_FILE", "",
		"file holding the bearer token for PUT /peers (canary.peersTokenSecret); re-read before every request")
	l.stringVar(&hostIP, "host-ip", "HOST_IP", "",
		"this node's IP, from the downward API (status.hostIP); PUT /peers is sent from it unless a token is set")
	l.probeVars(&a.Probes)
	var ltRaw logTemplateRaw
	l.logTemplateVars(&a.LogTemplates, &ltRaw)
	l.largeClusterVars(&a.LargeCluster)
	l.stringVar(&a.RemoteWriteAddressFile, "remote-write-address-file", "KUBEPULSE_REMOTE_WRITE_ADDRESS_FILE", "",
		"file holding the otelcol remote-write URL (written by the store-endpoint init container); empty = no address metrics")
	l.stringVar(&a.RemoteWriteService, "remote-write-service", "KUBEPULSE_REMOTE_WRITE_SERVICE", "",
		"<namespace>/<name> of the metrics store's Service, checked every 10 minutes against the address file")
	l.stringVar(&level, "log-level", "KUBEPULSE_LOG_LEVEL", "info", "debug, info, warn or error")
	if err := l.parse(src.Args); err != nil {
		return Agent{}, err
	}
	lvl, levelErr := parseLogLevel(level)
	a.LogLevel = lvl
	var hostErr error
	if hostIP != "" {
		addr, err := netip.ParseAddr(hostIP)
		if err != nil {
			hostErr = fmt.Errorf("host IP %q is not an IP literal", hostIP)
		} else {
			a.HostIP = addr.Unmap()
		}
	}
	ltErr := a.LogTemplates.finish(ltRaw)
	if err := errors.Join(levelErr, hostErr, ltErr, a.Validate()); err != nil {
		return Agent{}, err
	}
	return a, nil
}

// Validate reports every invalid setting.
func (a Agent) Validate() error {
	var errs []error
	if a.NodeName == "" {
		errs = append(errs, errors.New("node name is required: set NODE_NAME from the downward API (spec.nodeName) or --node-name"))
	} else if err := validateDNSSubdomain(a.NodeName, maxNodeNameLen); err != nil {
		errs = append(errs, fmt.Errorf("node name %q: %w", a.NodeName, err))
	}
	if err := validateDNSLabel(a.PodNamespace); err != nil {
		errs = append(errs, fmt.Errorf("pod namespace %q: %w", a.PodNamespace, err))
	}
	if a.HeartbeatSeconds < MinHeartbeatSeconds || a.HeartbeatSeconds > MaxHeartbeatSeconds {
		errs = append(errs, fmt.Errorf("heartbeat interval %ds is outside %d-%ds",
			a.HeartbeatSeconds, MinHeartbeatSeconds, MaxHeartbeatSeconds))
	}
	if a.ReportSeconds < MinReportSeconds || a.ReportSeconds > MaxReportSeconds {
		errs = append(errs, fmt.Errorf("report interval %ds is outside %d-%ds",
			a.ReportSeconds, MinReportSeconds, MaxReportSeconds))
	} else if a.ReportSeconds < a.HeartbeatSeconds {
		errs = append(errs, fmt.Errorf("report interval %ds is shorter than the heartbeat interval %ds",
			a.ReportSeconds, a.HeartbeatSeconds))
	}
	if err := validateListenAddr(a.MetricsAddr); err != nil {
		errs = append(errs, fmt.Errorf("metrics address %q: %w", a.MetricsAddr, err))
	}
	if !isCleanAbs(a.HostRoot) {
		errs = append(errs, fmt.Errorf("host root %q must be a clean absolute path", a.HostRoot))
	}
	if a.FactsIntervalMinutes < MinFactsMinutes || a.FactsIntervalMinutes > MaxFactsMinutes {
		errs = append(errs, fmt.Errorf("facts interval %dm is outside %d-%dm",
			a.FactsIntervalMinutes, MinFactsMinutes, MaxFactsMinutes))
	}
	if !isCleanAbs(a.StateDir) {
		errs = append(errs, fmt.Errorf("state directory %q must be a clean absolute path", a.StateDir))
	}
	if err := validatePort(a.CanaryPort); err != nil {
		errs = append(errs, fmt.Errorf("canary %w", err))
	}
	if sel, err := labels.Parse(a.CanarySelector); err != nil {
		errs = append(errs, fmt.Errorf("canary selector %q: %w", a.CanarySelector, err))
	} else if sel.Empty() {
		errs = append(errs, errors.New("canary selector is empty; it would select every pod in the namespace"))
	}
	if a.HostIP.IsValid() && (a.HostIP.Zone() != "" || a.HostIP.IsUnspecified() || a.HostIP.IsMulticast()) {
		errs = append(errs, fmt.Errorf("host IP %s is not a unicast address without a zone", a.HostIP))
	}
	if a.CanaryEnabled && !a.HostIP.IsValid() && a.PeersTokenFile == "" {
		errs = append(errs, errors.New("PUT /peers needs HOST_IP (downward API status.hostIP) or a peers token file; neither is set"))
	}
	if a.PeersTokenFile != "" && !isCleanAbs(a.PeersTokenFile) {
		errs = append(errs, fmt.Errorf("peers token file %q must be a clean absolute path", a.PeersTokenFile))
	}
	errs = append(errs, a.Probes.validate()...)
	errs = append(errs, a.LogTemplates.validate())
	errs = append(errs, a.LargeCluster.validate()...)
	errs = append(errs, a.validateRemoteWrite()...)
	return errors.Join(errs...)
}

// validateRemoteWrite checks the remote-write address settings.
func (a Agent) validateRemoteWrite() []error {
	var errs []error
	if a.RemoteWriteAddressFile != "" && !isCleanAbs(a.RemoteWriteAddressFile) {
		errs = append(errs, fmt.Errorf("remote-write address file %q must be a clean absolute path", a.RemoteWriteAddressFile))
	}
	if a.RemoteWriteService == "" {
		return errs
	}
	if a.RemoteWriteAddressFile == "" {
		errs = append(errs, errors.New("remote-write service is set without a remote-write address file to check it against"))
	}
	if _, _, err := SplitNamespacedName(a.RemoteWriteService); err != nil {
		errs = append(errs, fmt.Errorf("remote-write service %q: %w", a.RemoteWriteService, err))
	}
	return errs
}

// SplitNamespacedName splits "<namespace>/<name>", both DNS-1123 labels.
func SplitNamespacedName(s string) (namespace, name string, err error) {
	namespace, name, ok := strings.Cut(s, "/")
	if !ok {
		return "", "", errors.New("want <namespace>/<name>")
	}
	if err := validateDNSLabel(namespace); err != nil {
		return "", "", fmt.Errorf("namespace %w", err)
	}
	if err := validateDNSLabel(name); err != nil {
		return "", "", fmt.Errorf("name %w", err)
	}
	return namespace, name, nil
}

func isCleanAbs(p string) bool {
	return path.IsAbs(p) && path.Clean(p) == p
}

// HeartbeatInterval is HeartbeatSeconds as a duration.
func (a Agent) HeartbeatInterval() time.Duration {
	return time.Duration(a.HeartbeatSeconds) * time.Second
}

// ReportInterval is ReportSeconds as a duration.
func (a Agent) ReportInterval() time.Duration {
	return time.Duration(a.ReportSeconds) * time.Second
}

// FactsInterval is FactsIntervalMinutes as a duration.
func (a Agent) FactsInterval() time.Duration {
	return time.Duration(a.FactsIntervalMinutes) * time.Minute
}

// LeaseName is the name of this node's heartbeat Lease (docs/specs/crds.md).
func (a Agent) LeaseName() string {
	return leasePrefix + a.NodeName
}

// LogValue implements slog.LogValuer.
func (a Agent) LogValue() slog.Value {
	return slog.GroupValue(
		slog.String("node", a.NodeName),
		slog.String("namespace", a.PodNamespace),
		slog.Int("heartbeatSeconds", a.HeartbeatSeconds),
		slog.Int("reportSeconds", a.ReportSeconds),
		slog.String("metricsAddr", a.MetricsAddr),
		slog.String("hostRoot", a.HostRoot),
		slog.Int("factsIntervalMinutes", a.FactsIntervalMinutes),
		slog.Bool("factsReadKubeletConfig", a.FactsReadKubeletConfig),
		slog.Bool("factsReadStaticPods", a.FactsReadStaticPods),
		slog.String("stateDir", a.StateDir),
		slog.Bool("canaryEnabled", a.CanaryEnabled),
		slog.Int("canaryPort", a.CanaryPort),
		slog.String("canarySelector", a.CanarySelector),
		slog.String("hostIP", a.HostIP.String()),
		slog.String("peersTokenFile", a.PeersTokenFile),
		slog.Bool("probeCrossNodeEnabled", a.Probes.CrossNodeEnabled),
		slog.Int("probeIntervalSeconds", a.Probes.IntervalSeconds),
		slog.Int("probeTimeoutMs", a.Probes.TimeoutMs),
		slog.Bool("logTemplatesEnabled", a.LogTemplates.Enabled),
		slog.Any("logTemplatesPaths", a.LogTemplates.Paths),
		slog.Int("logTemplatesMaxPerContainer", a.LogTemplates.MaxTemplatesPerContainer),
		slog.Float64("logTemplatesSimilarityThreshold", a.LogTemplates.SimilarityThreshold),
		slog.Int("logTemplatesDepth", a.LogTemplates.Depth),
		slog.Any("logTemplatesRedact", a.LogTemplates.Redact),
		slog.Int("logTemplatesMaxLinesPerSecond", a.LogTemplates.MaxLinesPerSecond),
		slog.Int("logTemplatesMaxOpenFiles", a.LogTemplates.MaxOpenFiles),
		slog.String("largeCluster", a.LargeCluster.Mode),
		slog.Int("largeClusterAutoThresholdNodes", a.LargeCluster.AutoThresholdNodes),
		slog.Int("largeClusterMaxLeaseWritesPerSecond", a.LargeCluster.MaxLeaseWritesPerSecond),
		slog.Int("largeClusterSameZonePeers", a.LargeCluster.SameZonePeers),
		slog.Int("largeClusterCrossZonePeers", a.LargeCluster.CrossZonePeers),
		slog.String("remoteWriteAddressFile", a.RemoteWriteAddressFile),
		slog.String("remoteWriteService", a.RemoteWriteService),
		slog.String("logLevel", a.LogLevel.String()),
	)
}
