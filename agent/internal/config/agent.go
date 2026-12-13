package config

import (
	"errors"
	"fmt"
	"log/slog"
	"path"
	"time"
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
	// LogLevel is the minimum level logged.
	LogLevel slog.Level
}

// LoadAgent reads the agent's configuration from src and validates it. It returns
// flag.ErrHelp when the arguments ask for help.
func LoadAgent(src Source) (Agent, error) {
	l := newLoader("kubepulse-agent", src)
	var a Agent
	var level string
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
	l.stringVar(&level, "log-level", "KUBEPULSE_LOG_LEVEL", "info", "debug, info, warn or error")
	if err := l.parse(src.Args); err != nil {
		return Agent{}, err
	}
	lvl, levelErr := parseLogLevel(level)
	a.LogLevel = lvl
	if err := errors.Join(levelErr, a.Validate()); err != nil {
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
	if !path.IsAbs(a.HostRoot) || path.Clean(a.HostRoot) != a.HostRoot {
		errs = append(errs, fmt.Errorf("host root %q must be a clean absolute path", a.HostRoot))
	}
	if a.FactsIntervalMinutes < MinFactsMinutes || a.FactsIntervalMinutes > MaxFactsMinutes {
		errs = append(errs, fmt.Errorf("facts interval %dm is outside %d-%dm",
			a.FactsIntervalMinutes, MinFactsMinutes, MaxFactsMinutes))
	}
	return errors.Join(errs...)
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
		slog.String("logLevel", a.LogLevel.String()),
	)
}
