package largecluster

import (
	"bytes"
	"io"
	"log/slog"
	"strings"
	"testing"
	"time"

	"kubepulse.example.io/agent/internal/metrics"
)

func discard() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

func defaults(mode Mode) Config {
	return Config{
		Mode: mode, AutoThresholdNodes: DefaultAutoThresholdNodes, MaxLeaseWritesPerSecond: DefaultMaxLeaseWritesPerSecond,
		SameZonePeers: DefaultSameZonePeers, CrossZonePeers: DefaultCrossZonePeers,
		Heartbeat: 10 * time.Second, Report: 60 * time.Second, Logger: discard(),
	}
}

// TestHeartbeatAtScale is the spec's table (agent-protocol.md, "Large-cluster mode"): the
// effective interval, the silence threshold (3 intervals) and the worst-case cluster-wide renewal
// rate (every wait at 0.9 of the interval) at 10, 500, 5,000 and 10,000 nodes with the defaults.
func TestHeartbeatAtScale(t *testing.T) {
	for _, tc := range []struct {
		nodes       int
		active      bool
		interval    time.Duration
		reportAge   time.Duration
		reportAgeLT time.Duration // with log templates on
	}{
		{nodes: 10, active: false, interval: 10 * time.Second, reportAge: 60 * time.Second, reportAgeLT: 60 * time.Second},
		{nodes: 500, active: true, interval: 10 * time.Second, reportAge: 60 * time.Second, reportAgeLT: 60 * time.Second},
		{nodes: 5000, active: true, interval: 56 * time.Second, reportAge: 336 * time.Second, reportAgeLT: 240 * time.Second},
		{nodes: 10000, active: true, interval: 112 * time.Second, reportAge: 672 * time.Second, reportAgeLT: 240 * time.Second},
	} {
		s := New(defaults(ModeAuto))
		s.Observe(tc.nodes)
		if s.Active() != tc.active {
			t.Errorf("%d nodes: active = %v, want %v", tc.nodes, s.Active(), tc.active)
		}
		if got := s.Heartbeat(); got != tc.interval {
			t.Errorf("%d nodes: heartbeat = %v, want %v", tc.nodes, got, tc.interval)
		}
		if got := s.ReportMaxAge(); got != tc.reportAge {
			t.Errorf("%d nodes: report max age = %v, want %v", tc.nodes, got, tc.reportAge)
		}
		lt := defaults(ModeAuto)
		lt.LogTemplates = true
		withLT := New(lt)
		withLT.Observe(tc.nodes)
		if got := withLT.ReportMaxAge(); got != tc.reportAgeLT {
			t.Errorf("%d nodes, log templates on: report max age = %v, want %v", tc.nodes, got, tc.reportAgeLT)
		}
		// The bound the formula exists for, once the interval has grown past the base.
		if tc.interval > 10*time.Second {
			worst := float64(tc.nodes) / (0.9 * tc.interval.Seconds())
			if worst > DefaultMaxLeaseWritesPerSecond {
				t.Errorf("%d nodes: worst-case renewal rate %.1f/s exceeds %d/s", tc.nodes, worst, DefaultMaxLeaseWritesPerSecond)
			}
		}
	}
}

func TestHeartbeatFor(t *testing.T) {
	for _, tc := range []struct {
		base   time.Duration
		nodes  int
		rate   int
		want   time.Duration
		reason string
	}{
		{10 * time.Second, 0, 100, 10 * time.Second, "no count"},
		{10 * time.Second, 900, 100, 10 * time.Second, "ceil(900/90) = 10 equals the base"},
		{10 * time.Second, 901, 100, 11 * time.Second, "just past the base"},
		{10 * time.Second, 500, 10, 56 * time.Second, "a low write budget"},
		{10 * time.Second, 100000, 100, 300 * time.Second, "capped at 300 s"},
		{60 * time.Second, 5000, 100, 60 * time.Second, "never below the base"},
		{10 * time.Second, 5000, 0, 10 * time.Second, "no budget configured"},
	} {
		if got := HeartbeatFor(tc.base, tc.nodes, tc.rate); got != tc.want {
			t.Errorf("%s: HeartbeatFor(%v, %d, %d) = %v, want %v", tc.reason, tc.base, tc.nodes, tc.rate, got, tc.want)
		}
	}
}

func TestReportFor(t *testing.T) {
	for _, tc := range []struct {
		report, base, hb, limit, want time.Duration
	}{
		{60 * time.Second, 10 * time.Second, 10 * time.Second, MaxReport, 60 * time.Second},
		{60 * time.Second, 10 * time.Second, 56 * time.Second, MaxReport, 336 * time.Second},
		{60 * time.Second, 10 * time.Second, 300 * time.Second, MaxReport, 1800 * time.Second},
		{600 * time.Second, 10 * time.Second, 300 * time.Second, MaxReport, 3600 * time.Second},
		// Log templates cap the scaled value, but never below reportSeconds or the heartbeat.
		{60 * time.Second, 10 * time.Second, 300 * time.Second, MaxReportWithLogTemplates, 300 * time.Second},
		{600 * time.Second, 10 * time.Second, 20 * time.Second, MaxReportWithLogTemplates, 600 * time.Second},
	} {
		if got := ReportFor(tc.report, tc.base, tc.hb, tc.limit); got != tc.want {
			t.Errorf("ReportFor(%v, %v, %v, %v) = %v, want %v", tc.report, tc.base, tc.hb, tc.limit, got, tc.want)
		}
	}
}

func TestModes(t *testing.T) {
	off := New(defaults(ModeOff))
	off.Observe(10000)
	if off.Active() || off.Heartbeat() != 10*time.Second || off.ReportMaxAge() != 60*time.Second {
		t.Errorf("off at 10,000 nodes: active %v, heartbeat %v, report %v; want the configured values", off.Active(), off.Heartbeat(), off.ReportMaxAge())
	}
	on := New(defaults(ModeOn))
	if !on.Active() || on.Heartbeat() != 10*time.Second {
		t.Errorf("on before any count: active %v, heartbeat %v; want active with the base heartbeat", on.Active(), on.Heartbeat())
	}
	on.Observe(3)
	if !on.Active() {
		t.Error("on turned off at 3 nodes")
	}
	on.Observe(5000)
	if on.Heartbeat() != 56*time.Second {
		t.Errorf("on at 5,000 nodes: heartbeat %v, want 56s", on.Heartbeat())
	}
	zero := New(Config{})
	if zero.Mode() != ModeAuto || zero.Heartbeat() != 10*time.Second {
		t.Errorf("zero config: mode %q, heartbeat %v; want auto and 10s", zero.Mode(), zero.Heartbeat())
	}
	for _, s := range []string{"auto", "on", "off"} {
		if m, err := ParseMode(s); err != nil || string(m) != s {
			t.Errorf("ParseMode(%q) = %q, %v", s, m, err)
		}
	}
	for _, s := range []string{"", "On", "true", "large"} {
		if _, err := ParseMode(s); err == nil {
			t.Errorf("ParseMode(%q) accepted", s)
		}
	}
}

// TestAutoHysteresis: on at the threshold, off only below 90% of it.
func TestAutoHysteresis(t *testing.T) {
	s := New(defaults(ModeAuto))
	for i, step := range []struct {
		nodes   int
		active  bool
		changed bool
	}{
		{499, false, false},
		{500, true, true},
		{480, true, false},
		{450, true, false},
		{449, false, true},
		{499, false, false},
		{501, true, true},
	} {
		if changed := s.Observe(step.nodes); changed != step.changed || s.Active() != step.active {
			t.Errorf("step %d (%d nodes): active %v changed %v, want %v %v", i, step.nodes, s.Active(), changed, step.active, step.changed)
		}
	}
	if n, ok := s.Nodes(); !ok || n != 501 {
		t.Errorf("Nodes() = %d, %v", n, ok)
	}
}

func TestFamilies(t *testing.T) {
	s := New(defaults(ModeAuto))
	text := func() string {
		var b bytes.Buffer
		if err := metrics.WriteText(&b, s.Families("worker-1")); err != nil {
			t.Fatalf("WriteText: %v", err)
		}
		return b.String()
	}
	before := text()
	for _, want := range []string{
		`kubepulse_agent_large_cluster{node="worker-1"} 0`,
		`kubepulse_agent_heartbeat_interval_seconds{node="worker-1"} 10`,
	} {
		if !strings.Contains(before, want) {
			t.Errorf("before the first count, exposition lacks %q:\n%s", want, before)
		}
	}
	if strings.Contains(before, "kubepulse_agent_cluster_nodes") {
		t.Error("cluster_nodes exported before the canary informer counted the nodes")
	}
	s.Observe(5000)
	after := text()
	for _, want := range []string{
		`kubepulse_agent_large_cluster{node="worker-1"} 1`,
		`kubepulse_agent_cluster_nodes{node="worker-1"} 5000`,
		`kubepulse_agent_heartbeat_interval_seconds{node="worker-1"} 56`,
	} {
		if !strings.Contains(after, want) {
			t.Errorf("at 5,000 nodes, exposition lacks %q:\n%s", want, after)
		}
	}
}
