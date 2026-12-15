package probes

import (
	"bytes"
	"context"
	"io"
	"log/slog"
	"net/http"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	testingclock "k8s.io/utils/clock/testing"

	"kubepulse.example.io/agent/internal/metrics"
)

func discard() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

// localCanary serves an exposition on /metrics.
func localCanary(t *testing.T, text string) string {
	t.Helper()
	return newCanary(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/metrics" {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", metrics.ContentType)
		_, _ = io.WriteString(w, text)
	}))
}

func exposition(t *testing.T, p *Prober) string {
	t.Helper()
	var buf bytes.Buffer
	if err := metrics.WriteText(&buf, p.Families()); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	return buf.String()
}

func newProber(targets Targets, crossNode bool) *Prober {
	return New(Config{
		NodeName: "worker-1", Targets: func() Targets { return targets }, CrossNode: crossNode,
		Interval: 15 * time.Second, Timeout: 300 * time.Millisecond, Logger: discard(),
	})
}

func ptrValue(p *float64) any {
	if p == nil {
		return nil
	}
	return *p
}

func TestProberRound(t *testing.T) {
	remote := []string{
		newCanary(t, canaryHandler(http.StatusOK, 0, 0)),
		newCanary(t, canaryHandler(http.StatusOK, 0, 0)),
		newCanary(t, canaryHandler(http.StatusServiceUnavailable, 0, 0)),
		newCanary(t, canaryHandler(http.StatusOK, 5*time.Second, 0)), // times out
	}
	local := localCanary(t, canaryExposition(t))
	ctx := context.Background()

	t.Run("host probes and the local canary", func(t *testing.T) {
		p := newProber(Targets{Local: local, Remote: remote}, true)
		start := time.Now()
		p.round(ctx)
		if d := time.Since(start); d > 3*time.Second {
			t.Fatalf("round took %v; the stalled peer should time out after 300ms", d)
		}
		r := p.Ratios()
		// cross_node_host is 2/4; the canary's cross_node_pod is 0.75; the lower one wins.
		if ptrValue(r.CrossNode) != 0.5 || ptrValue(r.DNS) != 1.0 || ptrValue(r.LargePayload) != 0.0 {
			t.Errorf("ratios = %v %v %v, want 0.5 1 0", ptrValue(r.CrossNode), ptrValue(r.DNS), ptrValue(r.LargePayload))
		}
		text := exposition(t, p)
		for _, want := range []string{
			`kubepulse_probe_success_ratio{node="worker-1",probe="cross_node_host",source="agent"} 0.5`,
			`kubepulse_probe_success_ratio{node="worker-1",probe="cross_node_pod",source="canary"} 0.75`,
			`kubepulse_probe_success_ratio{node="worker-1",probe="dns",source="canary"} 1`,
			`kubepulse_probe_success_ratio{node="worker-1",probe="large_payload",source="canary"} 0`,
			`kubepulse_probe_latency_seconds_count{node="worker-1",probe="cross_node_host"} 2`,
			`kubepulse_probe_latency_seconds_count{node="worker-1",probe="cross_node_pod"} 3`,
		} {
			if !strings.Contains(text, want+"\n") {
				t.Errorf("exposition lacks %q:\n%s", want, text)
			}
		}
		if strings.Contains(text, "canary-node") || strings.Contains(text, `probe="cross_node_host",source="canary"`) {
			t.Errorf("exposition keeps the canary's node label or its cross_node_host series:\n%s", text)
		}
	})

	t.Run("pod-to-pod lower than host-to-pod", func(t *testing.T) {
		p := newProber(Targets{Local: local, Remote: remote[:2]}, true)
		p.round(ctx)
		if got := ptrValue(p.Ratios().CrossNode); got != 0.75 {
			t.Errorf("crossNode = %v, want the canary's 0.75 (lower than the host's 1)", got)
		}
	})

	t.Run("local canary unreachable", func(t *testing.T) {
		p := newProber(Targets{Local: "127.0.0.1:1", Remote: remote[:1]}, true)
		p.round(ctx)
		r := p.Ratios()
		if r.CrossNode != nil || r.DNS != nil || r.LargePayload != nil {
			t.Errorf("ratios = %v %v %v, want all unknown: a healthy host path must not stand in for the missing pod path", ptrValue(r.CrossNode), ptrValue(r.DNS), ptrValue(r.LargePayload))
		}
		if strings.Contains(exposition(t, p), `source="canary"`) {
			t.Error("canary series exported although the scrape failed")
		}
	})

	t.Run("canary scraped without pod-to-pod samples (peers never delivered)", func(t *testing.T) {
		var kept []string
		for _, l := range strings.Split(canaryExposition(t), "\n") {
			if !strings.Contains(l, `probe="cross_node_pod"`) {
				kept = append(kept, l)
			}
		}
		p := newProber(Targets{Local: localCanary(t, strings.Join(kept, "\n")), Remote: remote[:1]}, true)
		p.round(ctx)
		r := p.Ratios()
		if r.CrossNode != nil {
			t.Errorf("crossNode = %v, want unknown while cross_node_pod has no samples (host ratio is 1)", ptrValue(r.CrossNode))
		}
		if ptrValue(r.DNS) != 1.0 {
			t.Errorf("dns = %v, want 1", ptrValue(r.DNS))
		}
	})

	t.Run("cross-node probes disabled", func(t *testing.T) {
		p := newProber(Targets{Local: local, Remote: remote}, false)
		p.round(ctx)
		if got := ptrValue(p.Ratios().CrossNode); got != 0.75 {
			t.Errorf("crossNode = %v, want the canary's 0.75", got)
		}
		if strings.Contains(exposition(t, p), "cross_node_host") {
			t.Error("cross_node_host exported although the host probes are disabled")
		}
	})

	t.Run("no canaries at all", func(t *testing.T) {
		p := newProber(Targets{}, true)
		p.round(ctx)
		if r := p.Ratios(); r.CrossNode != nil || r.DNS != nil || r.LargePayload != nil {
			t.Errorf("ratios without canaries = %+v, want all unknown", r)
		}
		text := exposition(t, p)
		if strings.Contains(text, "kubepulse_probe_success_ratio") {
			t.Errorf("a ratio without data was exported:\n%s", text)
		}
	})
}

func TestProberRunSchedulesRounds(t *testing.T) {
	fc := testingclock.NewFakeClock(time.Date(2026, 12, 15, 10, 0, 0, 0, time.UTC))
	var rounds atomic.Int32
	var targetCalls atomic.Int32
	p := New(Config{
		NodeName: "worker-1",
		Targets:  func() Targets { targetCalls.Add(1); return Targets{} },
		Interval: 15 * time.Second, Timeout: time.Second, Clock: fc, Logger: discard(),
		OnRound: func() { rounds.Add(1) },
	})
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { p.Run(ctx); close(done) }()

	waitFor(t, func() bool { return rounds.Load() == 1 && fc.HasWaiters() })
	fc.Step(14 * time.Second)
	time.Sleep(20 * time.Millisecond)
	if rounds.Load() != 1 {
		t.Fatalf("a round ran before the interval elapsed")
	}
	fc.Step(time.Second)
	waitFor(t, func() bool { return rounds.Load() == 2 })
	if targetCalls.Load() != 2 {
		t.Errorf("Targets called %d times, want once per round", targetCalls.Load())
	}
	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not stop")
	}
}

func waitFor(t *testing.T, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatal("condition not reached within 5s")
		}
		time.Sleep(time.Millisecond)
	}
}
