package config

import (
	"fmt"
	"time"
)

// Probe defaults (docs/specs/config.md: agent.probes.crossNode).
const (
	DefaultProbeIntervalSeconds = 15
	DefaultProbeTimeoutMs       = 2000
)

// Bounds on the probe settings. They equal the chart's values.schema.json bounds, so every value
// the chart accepts starts the agent; a timeout longer than the interval is clamped (Timeout).
const (
	MinProbeIntervalSeconds = 1
	MaxProbeIntervalSeconds = 3600
	MinProbeTimeoutMs       = 1
	MaxProbeTimeoutMs       = 60000
)

// Probes are the cross-node probe settings the agent and the canary share
// (agent.probes.crossNode).
type Probes struct {
	// CrossNodeEnabled turns the cross-node probes on (agent: host to remote canaries; canary:
	// pod to pod).
	CrossNodeEnabled bool
	// IntervalSeconds is the probe round interval.
	IntervalSeconds int
	// TimeoutMs is the timeout of one probe.
	TimeoutMs int
}

func (l *loader) probeVars(p *Probes) {
	l.boolVar(&p.CrossNodeEnabled, "probe-cross-node-enabled", "KUBEPULSE_PROBE_CROSS_NODE_ENABLED", true,
		"probe the remote canaries every interval")
	l.intVar(&p.IntervalSeconds, "probe-interval-seconds", "KUBEPULSE_PROBE_INTERVAL_SECONDS", DefaultProbeIntervalSeconds,
		"probe round interval in seconds")
	l.intVar(&p.TimeoutMs, "probe-timeout-ms", "KUBEPULSE_PROBE_TIMEOUT_MS", DefaultProbeTimeoutMs,
		"timeout of one probe in milliseconds; capped at the interval")
}

func (p Probes) validate() []error {
	var errs []error
	if p.IntervalSeconds < MinProbeIntervalSeconds || p.IntervalSeconds > MaxProbeIntervalSeconds {
		errs = append(errs, fmt.Errorf("probe interval %ds is outside %d-%ds",
			p.IntervalSeconds, MinProbeIntervalSeconds, MaxProbeIntervalSeconds))
	}
	if p.TimeoutMs < MinProbeTimeoutMs || p.TimeoutMs > MaxProbeTimeoutMs {
		errs = append(errs, fmt.Errorf("probe timeout %dms is outside %d-%dms",
			p.TimeoutMs, MinProbeTimeoutMs, MaxProbeTimeoutMs))
	}
	return errs
}

// Interval is IntervalSeconds as a duration.
func (p Probes) Interval() time.Duration {
	return time.Duration(p.IntervalSeconds) * time.Second
}

// Timeout is the effective timeout of one probe: TimeoutMs, but never longer than the interval,
// so a round of probes cannot outlast the next one.
func (p Probes) Timeout() time.Duration {
	return min(time.Duration(p.TimeoutMs)*time.Millisecond, p.Interval())
}
