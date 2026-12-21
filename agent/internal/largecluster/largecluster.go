// Package largecluster decides when the agent runs in large-cluster mode and derives the
// intervals that grow with the node count (docs/specs/agent-protocol.md, "Large-cluster mode").
//
// The node count N is the number of nodes running a canary pod, this node included, as the peers
// informer sees them: it costs no request and no RBAC beyond what canary discovery has. Without
// the canary there is no count, so the mode never turns on in auto and "on" keeps the base
// heartbeat.
//
// While the mode is active:
//   - the heartbeat interval is max(heartbeatSeconds, ceil(N / (0.9 × R))) seconds, at most
//     300 s, where R is maxLeaseWritesPerSecond. Every wait is drawn from [0.9, 1.0] × the
//     interval, so the cluster-wide renewal rate stays at or below R;
//   - the NodeReport max age is reportSeconds scaled by the same factor (effective heartbeat ÷
//     heartbeatSeconds), never below reportSeconds or the effective heartbeat, and at most
//     3600 s, or 240 s while log-template mining is on;
//   - the canary peers are a zone-aware sample (package peers) instead of the full mesh.
//
// In auto, the mode turns on at autoThresholdNodes and off again below 90% of it, so a cluster
// hovering around the threshold does not flip between the full mesh and the sample.
package largecluster

import (
	"fmt"
	"log/slog"
	"math"
	"sync"
	"time"

	"kubepulse.example.io/agent/internal/metrics"
)

// Mode is agent.largeCluster.mode.
type Mode string

// Modes.
const (
	ModeAuto Mode = "auto"
	ModeOn   Mode = "on"
	ModeOff  Mode = "off"
)

// ParseMode parses auto, on or off.
func ParseMode(s string) (Mode, error) {
	switch m := Mode(s); m {
	case ModeAuto, ModeOn, ModeOff:
		return m, nil
	}
	return "", fmt.Errorf("large-cluster mode %q: want auto, on or off", s)
}

// Defaults (docs/specs/config.md, agent.largeCluster).
const (
	DefaultAutoThresholdNodes      = 500
	DefaultMaxLeaseWritesPerSecond = 100
	DefaultSameZonePeers           = 16
	DefaultCrossZonePeers          = 16
)

// Limits of the derived intervals.
const (
	// MaxHeartbeat is the largest heartbeat interval (agent.heartbeatSeconds' upper bound).
	MaxHeartbeat = 300 * time.Second
	// MaxReport is the largest NodeReport max age (agent.reportSeconds' upper bound).
	MaxReport = 3600 * time.Second
	// MaxReportWithLogTemplates keeps every log template in at least one write: a template is
	// listed for 5 minutes, so a write at least every 4 minutes carries each one.
	MaxReportWithLogTemplates = 240 * time.Second
	// jitterFloor is the shortest heartbeat wait as a share of the interval (package heartbeat).
	jitterFloor = 0.9
	// offFraction is the share of the threshold below which auto mode turns off again.
	offFraction = 0.9
)

// Config configures a State.
type Config struct {
	Mode                    Mode
	AutoThresholdNodes      int
	MaxLeaseWritesPerSecond int
	SameZonePeers           int
	CrossZonePeers          int
	// Heartbeat and Report are agent.heartbeatSeconds and agent.reportSeconds.
	Heartbeat time.Duration
	Report    time.Duration
	// LogTemplates is agent.logTemplates.enabled; it caps the scaled report max age.
	LogTemplates bool
	// Logger defaults to slog.Default().
	Logger *slog.Logger
}

// State holds the node count and whether large-cluster mode is active. It is safe for
// concurrent use: the peers watcher writes the count, the heartbeat and the reporter read the
// intervals.
type State struct {
	cfg Config

	mu     sync.Mutex
	nodes  int
	known  bool
	active bool
}

// New returns a State. Zero values in cfg take the defaults, so a zero Config is auto mode.
func New(cfg Config) *State {
	if cfg.Mode == "" {
		cfg.Mode = ModeAuto
	}
	if cfg.AutoThresholdNodes <= 0 {
		cfg.AutoThresholdNodes = DefaultAutoThresholdNodes
	}
	if cfg.MaxLeaseWritesPerSecond <= 0 {
		cfg.MaxLeaseWritesPerSecond = DefaultMaxLeaseWritesPerSecond
	}
	if cfg.SameZonePeers <= 0 {
		cfg.SameZonePeers = DefaultSameZonePeers
	}
	if cfg.CrossZonePeers <= 0 {
		cfg.CrossZonePeers = DefaultCrossZonePeers
	}
	if cfg.Heartbeat <= 0 {
		cfg.Heartbeat = 10 * time.Second
	}
	if cfg.Report <= 0 {
		cfg.Report = 60 * time.Second
	}
	if cfg.Logger == nil {
		cfg.Logger = slog.Default()
	}
	return &State{cfg: cfg, active: cfg.Mode == ModeOn}
}

// Mode returns the configured mode.
func (s *State) Mode() Mode { return s.cfg.Mode }

// Observe records the node count (nodes running a canary pod, this one included) and updates
// whether the mode is active. It reports whether that changed.
func (s *State) Observe(nodes int) bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	prevNodes, prevActive := s.nodes, s.active
	s.nodes, s.known = nodes, true
	if s.cfg.Mode == ModeAuto {
		s.active = autoActive(s.active, nodes, s.cfg.AutoThresholdNodes)
	}
	if s.active != prevActive {
		hb := s.heartbeatLocked()
		if s.active {
			s.cfg.Logger.Info("large-cluster mode on: sampled canary peers and a scaled heartbeat",
				"nodes", nodes, "threshold", s.cfg.AutoThresholdNodes, "heartbeatSeconds", int(hb.Seconds()))
		} else {
			s.cfg.Logger.Info("large-cluster mode off: full canary mesh and the configured heartbeat",
				"nodes", nodes, "threshold", s.cfg.AutoThresholdNodes)
		}
		return true
	}
	if s.active && prevNodes != nodes && HeartbeatFor(s.cfg.Heartbeat, prevNodes, s.cfg.MaxLeaseWritesPerSecond) !=
		HeartbeatFor(s.cfg.Heartbeat, nodes, s.cfg.MaxLeaseWritesPerSecond) {
		s.cfg.Logger.Debug("heartbeat interval follows the node count", "nodes", nodes,
			"heartbeatSeconds", int(s.heartbeatLocked().Seconds()))
	}
	return false
}

// autoActive applies the auto threshold with hysteresis: on at threshold nodes, off below 90%
// of it.
func autoActive(active bool, nodes, threshold int) bool {
	if active {
		return float64(nodes) >= offFraction*float64(threshold)
	}
	return nodes >= threshold
}

// Active reports whether large-cluster mode is on.
func (s *State) Active() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.active
}

// Nodes returns the last node count and whether there is one.
func (s *State) Nodes() (int, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.nodes, s.known
}

// SamplePeers returns the same-zone and cross-zone sample sizes.
func (s *State) SamplePeers() (same, cross int) {
	return s.cfg.SameZonePeers, s.cfg.CrossZonePeers
}

// Heartbeat returns the effective heartbeat interval.
func (s *State) Heartbeat() time.Duration {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.heartbeatLocked()
}

func (s *State) heartbeatLocked() time.Duration {
	if !s.active || !s.known {
		return s.cfg.Heartbeat
	}
	return HeartbeatFor(s.cfg.Heartbeat, s.nodes, s.cfg.MaxLeaseWritesPerSecond)
}

// ReportMaxAge returns the effective NodeReport max age.
func (s *State) ReportMaxAge() time.Duration {
	s.mu.Lock()
	defer s.mu.Unlock()
	if !s.active || !s.known {
		return s.cfg.Report
	}
	limit := MaxReport
	if s.cfg.LogTemplates {
		limit = MaxReportWithLogTemplates
	}
	return ReportFor(s.cfg.Report, s.cfg.Heartbeat, s.heartbeatLocked(), limit)
}

// HeartbeatFor is the heartbeat interval for nodes nodes in large-cluster mode:
// max(base, ceil(nodes / (0.9 × maxWritesPerSecond))) seconds, at most MaxHeartbeat but never
// below base. Each renewal waits at least 0.9 of the interval, so nodes agents together renew
// at most maxWritesPerSecond times a second (up to the 300 s cap: about 27,000 nodes at 100/s).
func HeartbeatFor(base time.Duration, nodes, maxWritesPerSecond int) time.Duration {
	if nodes <= 0 || maxWritesPerSecond <= 0 {
		return base
	}
	// ceil(nodes / (0.9 R)) = ceil(10 nodes / 9 R), in integers.
	den := int64(9) * int64(maxWritesPerSecond)
	secs := (int64(10)*int64(nodes) + den - 1) / den
	d := time.Duration(secs) * time.Second
	d = min(d, MaxHeartbeat)
	return max(d, base)
}

// ReportFor is the NodeReport max age in large-cluster mode: report scaled by heartbeat ÷
// base, at most limit, but never below report or heartbeat (two writes are at least one
// heartbeat apart anyway).
func ReportFor(report, base, heartbeat, limit time.Duration) time.Duration {
	if base <= 0 {
		return max(report, heartbeat)
	}
	// Whole seconds, rounded up (in float64: the product of two durations overflows int64).
	scaled := time.Duration(math.Ceil(report.Seconds()*heartbeat.Seconds()/base.Seconds())) * time.Second
	return max(min(scaled, limit), report, heartbeat)
}

// Families returns kubepulse_agent_large_cluster, kubepulse_agent_heartbeat_interval_seconds and,
// once the canary informer has counted the nodes, kubepulse_agent_cluster_nodes.
func (s *State) Families(node string) []metrics.Family {
	s.mu.Lock()
	active, nodes, known, hb := s.active, s.nodes, s.known, s.heartbeatLocked()
	s.mu.Unlock()
	on := 0.0
	if active {
		on = 1
	}
	lc := metrics.AgentLargeCluster.Family()
	lc.Samples = []metrics.Sample{metrics.AgentLargeCluster.Sample(on, node)}
	iv := metrics.AgentHeartbeatIntervalSeconds.Family()
	iv.Samples = []metrics.Sample{metrics.AgentHeartbeatIntervalSeconds.Sample(hb.Seconds(), node)}
	out := []metrics.Family{lc}
	if known {
		cn := metrics.AgentClusterNodes.Family()
		cn.Samples = []metrics.Sample{metrics.AgentClusterNodes.Sample(float64(nodes), node)}
		out = append(out, cn)
	}
	return append(out, iv)
}
