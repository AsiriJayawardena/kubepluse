package config

import "fmt"

// Large-cluster defaults (docs/specs/config.md, agent.largeCluster; agent-protocol.md,
// "Large-cluster mode"). Keep them equal to package largecluster's.
const (
	DefaultLargeClusterMode           = "auto"
	DefaultLargeClusterAutoNodes      = 500
	DefaultLargeClusterMaxLeaseWrites = 100
	DefaultLargeClusterSameZonePeers  = 16
	DefaultLargeClusterCrossZonePeers = 16
)

// Bounds on the large-cluster settings; they equal the chart's values.schema.json bounds.
const (
	MinLargeClusterAutoNodes      = 10
	MaxLargeClusterAutoNodes      = 100000
	MinLargeClusterMaxLeaseWrites = 1
	MaxLargeClusterMaxLeaseWrites = 10000
	MinLargeClusterZonePeers      = 1
	MaxLargeClusterZonePeers      = 256
)

// LargeCluster is agent.largeCluster.
type LargeCluster struct {
	// Mode is auto (on from AutoThresholdNodes nodes), on or off.
	Mode string
	// AutoThresholdNodes is the node count at which auto turns the mode on (off again below 90%).
	AutoThresholdNodes int
	// MaxLeaseWritesPerSecond bounds the cluster-wide heartbeat renewal rate; the heartbeat
	// interval grows with the node count to keep it.
	MaxLeaseWritesPerSecond int
	// SameZonePeers and CrossZonePeers are the sample's quotas per node.
	SameZonePeers  int
	CrossZonePeers int
}

func (l *loader) largeClusterVars(lc *LargeCluster) {
	l.stringVar(&lc.Mode, "large-cluster", "KUBEPULSE_LARGE_CLUSTER", DefaultLargeClusterMode,
		"large-cluster mode: auto (by node count), on or off")
	l.intVar(&lc.AutoThresholdNodes, "large-cluster-auto-threshold-nodes", "KUBEPULSE_LARGE_CLUSTER_AUTO_THRESHOLD_NODES",
		DefaultLargeClusterAutoNodes, "node count at which auto turns large-cluster mode on (off again below 90%)")
	l.intVar(&lc.MaxLeaseWritesPerSecond, "large-cluster-max-lease-writes-per-second",
		"KUBEPULSE_LARGE_CLUSTER_MAX_LEASE_WRITES_PER_SECOND", DefaultLargeClusterMaxLeaseWrites,
		"cluster-wide heartbeat renewals per second that the scaled interval keeps to")
	l.intVar(&lc.SameZonePeers, "large-cluster-same-zone-peers", "KUBEPULSE_LARGE_CLUSTER_SAME_ZONE_PEERS",
		DefaultLargeClusterSameZonePeers, "sampled canary peers in this node's zone")
	l.intVar(&lc.CrossZonePeers, "large-cluster-cross-zone-peers", "KUBEPULSE_LARGE_CLUSTER_CROSS_ZONE_PEERS",
		DefaultLargeClusterCrossZonePeers, "sampled canary peers in other zones")
}

func (lc LargeCluster) validate() []error {
	var errs []error
	switch lc.Mode {
	case "auto", "on", "off":
	default:
		errs = append(errs, fmt.Errorf("large-cluster mode %q: want auto, on or off", lc.Mode))
	}
	if lc.AutoThresholdNodes < MinLargeClusterAutoNodes || lc.AutoThresholdNodes > MaxLargeClusterAutoNodes {
		errs = append(errs, fmt.Errorf("large-cluster auto threshold %d nodes is outside %d-%d",
			lc.AutoThresholdNodes, MinLargeClusterAutoNodes, MaxLargeClusterAutoNodes))
	}
	if lc.MaxLeaseWritesPerSecond < MinLargeClusterMaxLeaseWrites || lc.MaxLeaseWritesPerSecond > MaxLargeClusterMaxLeaseWrites {
		errs = append(errs, fmt.Errorf("large-cluster max lease writes %d/s is outside %d-%d",
			lc.MaxLeaseWritesPerSecond, MinLargeClusterMaxLeaseWrites, MaxLargeClusterMaxLeaseWrites))
	}
	for _, p := range []struct {
		name string
		v    int
	}{{"same-zone", lc.SameZonePeers}, {"cross-zone", lc.CrossZonePeers}} {
		if p.v < MinLargeClusterZonePeers || p.v > MaxLargeClusterZonePeers {
			errs = append(errs, fmt.Errorf("large-cluster %s peers %d is outside %d-%d",
				p.name, p.v, MinLargeClusterZonePeers, MaxLargeClusterZonePeers))
		}
	}
	return errs
}
