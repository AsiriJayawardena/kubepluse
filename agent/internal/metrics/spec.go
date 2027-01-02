package metrics

import "fmt"

// Desc declares a metric family: its name, type, label names (in order) and help text.
type Desc struct {
	Name   string
	Type   Type
	Labels []string
	Help   string
}

// Family returns an empty family for d.
func (d Desc) Family() Family {
	return Family{Name: d.Name, Help: d.Help, Type: d.Type}
}

// Sample pairs d's label names with values, in order. It panics when the number of values
// differs from the number of labels, which is a programming error.
func (d Desc) Sample(value float64, labelValues ...string) Sample {
	if len(labelValues) != len(d.Labels) {
		panic(fmt.Sprintf("metrics: %s takes %d label values, got %d", d.Name, len(d.Labels), len(labelValues)))
	}
	s := Sample{Value: value}
	if len(d.Labels) > 0 {
		s.Labels = make([]Label, len(d.Labels))
		for i, name := range d.Labels {
			s.Labels[i] = Label{Name: name, Value: labelValues[i]} //nolint:gosec // G602: the lengths are equal, checked above
		}
	}
	return s
}

// The agent's metric families, exactly as in docs/specs/agent-protocol.md ("Metrics").
// spec_test.go checks names, types and labels against the spec table. The canary also writes
// ProbeSuccessRatio and ProbeLatencySeconds (source="canary"), which the agent re-exports.
var (
	ProbeSuccessRatio = Desc{
		Name: "kubepulse_probe_success_ratio", Type: TypeGauge,
		Labels: []string{"node", "probe", "source"},
		Help:   "Share of successful probes in the last probe interval.",
	}
	ProbeLatencySeconds = Desc{
		Name: "kubepulse_probe_latency_seconds", Type: TypeHistogram,
		Labels: []string{"node", "probe"},
		Help:   "Probe round-trip latency in seconds.",
	}
	ProbeAttemptsTotal = Desc{
		Name: "kubepulse_probe_attempts_total", Type: TypeCounter,
		Labels: []string{"node", "probe", "source"},
		Help:   "Probes started, by probe kind.",
	}
	ProbeFailuresTotal = Desc{
		Name: "kubepulse_probe_failures_total", Type: TypeCounter,
		Labels: []string{"node", "probe", "source", "reason"},
		Help:   "Probes that failed, by probe kind and reason.",
	}
	LogtplEventsTotal = Desc{
		Name: "kubepulse_logtpl_events_total", Type: TypeCounter,
		Labels: []string{"node", "namespace", "container", "template_id", "level"},
		Help:   "Log lines matched to a log template.",
	}
	LogtplNewTemplatesTotal = Desc{
		Name: "kubepulse_logtpl_new_templates_total", Type: TypeCounter,
		Labels: []string{"node", "namespace", "container"},
		Help:   "Log templates created.",
	}
	UpgradeWindow = Desc{
		Name: "kubepulse_upgrade_window", Type: TypeGauge,
		Labels: []string{"node", "reason"},
		Help:   "1 while the node is in an upgrade window for the given reason, else 0.",
	}
	AgentQueueBytes = Desc{
		Name: "kubepulse_agent_queue_bytes", Type: TypeGauge,
		Labels: []string{"node"},
		Help:   "Bytes waiting in the data-channel queue.",
	}
	AgentHeartbeatFailuresTotal = Desc{
		Name: "kubepulse_agent_heartbeat_failures_total", Type: TypeCounter,
		Labels: []string{"node"},
		Help:   "Failed heartbeat Lease renewals.",
	}
	AgentDroppedLogLinesTotal = Desc{
		Name: "kubepulse_agent_dropped_log_lines_total", Type: TypeCounter,
		Labels: []string{"node", "reason"},
		Help:   "Log lines dropped before mining, by reason.",
	}
	AgentPeerUpdatesTotal = Desc{
		Name: "kubepulse_agent_peer_updates_total", Type: TypeCounter,
		Labels: []string{"node", "result"},
		Help:   "PUT /peers requests the agent sent to its local canary, by result.",
	}
	AgentPeerSourceFallbackTotal = Desc{
		Name: "kubepulse_agent_peer_source_fallback_total", Type: TypeCounter,
		Labels: []string{"node"},
		Help:   "PUT /peers connections that could not bind the node IP as source and used the default address.",
	}
	AgentLargeCluster = Desc{
		Name: "kubepulse_agent_large_cluster", Type: TypeGauge,
		Labels: []string{"node"},
		Help:   "1 while large-cluster mode is active (sampled canary peers, scaled heartbeat), else 0.",
	}
	AgentClusterNodes = Desc{
		Name: "kubepulse_agent_cluster_nodes", Type: TypeGauge,
		Labels: []string{"node"},
		Help:   "Nodes running a canary pod, this one included, as the agent's canary informer sees them.",
	}
	AgentHeartbeatIntervalSeconds = Desc{
		Name: "kubepulse_agent_heartbeat_interval_seconds", Type: TypeGauge,
		Labels: []string{"node"},
		Help:   "Effective heartbeat Lease renewal interval in seconds.",
	}
	AgentPeers = Desc{
		Name: "kubepulse_agent_peers", Type: TypeGauge,
		Labels: []string{"node", "set"},
		Help:   "Remote canaries: usable (remote), in the probed list (selected), and the selected ones in this node's zone or not (same_zone, cross_zone; large-cluster mode only).",
	}
	AgentPeerCoverage = Desc{
		Name: "kubepulse_agent_peer_coverage", Type: TypeGauge,
		Labels: []string{"node"},
		Help:   "Fewest other nodes that probe each node under the current peer selection, by construction.",
	}
	AgentRemoteWriteAddress = Desc{
		Name: "kubepulse_agent_remote_write_address", Type: TypeGauge,
		Labels: []string{"node", "mode"},
		Help:   "1 for how the otelcol sidecar addresses the metrics store (service: the Service's ClusterIP; dns: its DNS name), 0 for the other mode.",
	}
	AgentRemoteWriteAddressStale = Desc{
		Name: "kubepulse_agent_remote_write_address_stale", Type: TypeGauge,
		Labels: []string{"node"},
		Help:   "1 when the metrics store's Service no longer matches the remote-write address this pod started with (restart the agent pods), else 0.",
	}
	AgentBuildInfo = Desc{
		Name: "kubepulse_agent_build_info", Type: TypeGauge,
		Labels: []string{"version", "commit"},
		Help:   "Constant 1, labelled with the agent build's version and commit.",
	}
)

// Spec returns the agent's and the canary's metric families in the order of the "Metrics" table
// of docs/specs/agent-protocol.md.
func Spec() []Desc {
	return []Desc{
		ProbeSuccessRatio,
		ProbeLatencySeconds,
		ProbeAttemptsTotal,
		ProbeFailuresTotal,
		LogtplEventsTotal,
		LogtplNewTemplatesTotal,
		UpgradeWindow,
		AgentQueueBytes,
		AgentHeartbeatFailuresTotal,
		AgentDroppedLogLinesTotal,
		AgentPeerUpdatesTotal,
		AgentPeerSourceFallbackTotal,
		AgentLargeCluster,
		AgentClusterNodes,
		AgentHeartbeatIntervalSeconds,
		AgentPeers,
		AgentPeerCoverage,
		AgentRemoteWriteAddress,
		AgentRemoteWriteAddressStale,
		AgentBuildInfo,
		CanaryBuildInfo,
		CanaryPeers,
		CanaryPeerUpdatesTotal,
	}
}

// Canary metric families.
var (
	CanaryBuildInfo = Desc{
		Name: "kubepulse_canary_build_info", Type: TypeGauge,
		Labels: []string{"version", "commit"},
		Help:   "Constant 1, labelled with the canary build's version and commit.",
	}
	CanaryPeers = Desc{
		Name: "kubepulse_canary_peers", Type: TypeGauge,
		Help: "Peers in the list most recently accepted by PUT /peers.",
	}
	CanaryPeerUpdatesTotal = Desc{
		Name: "kubepulse_canary_peer_updates_total", Type: TypeCounter,
		Labels: []string{"result"},
		Help:   "PUT /peers requests by result (accepted, unauthorized, forbidden, invalid).",
	}
)

// BuildInfo returns the family d, which must have exactly the labels version and commit in that
// order, holding the constant sample 1. It panics otherwise, which is a programming error.
func BuildInfo(d Desc, version, commit string) Family {
	if len(d.Labels) != 2 || d.Labels[0] != "version" || d.Labels[1] != "commit" {
		panic(fmt.Sprintf("metrics: %s is not a build-info family (labels %v)", d.Name, d.Labels))
	}
	f := d.Family()
	f.Samples = []Sample{d.Sample(1, version, commit)}
	return f
}
