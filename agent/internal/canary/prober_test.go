package canary

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"kubepulse.example.io/agent/internal/metrics"
	"kubepulse.example.io/agent/internal/probes"
)

type fakeResolver map[string][]string

func (f fakeResolver) LookupHost(ctx context.Context, host string) ([]string, error) {
	if host == "slow.example" {
		<-ctx.Done()
		return nil, ctx.Err()
	}
	addrs, ok := f[host]
	if !ok {
		return nil, errors.New("no such host")
	}
	return addrs, nil
}

// peerServer runs a canary handler (real /ok and /large) and returns its "host:port".
func peerServer(t *testing.T, largeBytes int) string {
	t.Helper()
	s := newServer(t, func(o *Options) { o.LargePayloadBytes = largeBytes })
	srv := httptest.NewServer(s.Handler())
	t.Cleanup(srv.Close)
	return strings.TrimPrefix(srv.URL, "http://")
}

func brokenPeer(t *testing.T) string {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		http.Error(w, "broken", http.StatusInternalServerError)
	}))
	t.Cleanup(srv.Close)
	return strings.TrimPrefix(srv.URL, "http://")
}

func newProber(targets func() ([]string, bool), pick int, mutate func(*ProberConfig)) *Prober {
	cfg := ProberConfig{
		NodeName: "worker-2", Targets: targets,
		CrossNode: true, DNS: true, LargePayload: true,
		DNSNames:          []string{"kubernetes.default.svc.cluster.local", "missing.example"},
		LargePayloadBytes: 9000, Interval: 15 * time.Second, Timeout: 500 * time.Millisecond,
		Resolver: fakeResolver{"kubernetes.default.svc.cluster.local": {"10.96.0.1"}, "empty.example": {}},
		Intn:     func(int) int { return pick },
		Logger:   slog.New(slog.NewTextHandler(io.Discard, nil)),
	}
	if mutate != nil {
		mutate(&cfg)
	}
	return NewProber(cfg)
}

func TestProberRound(t *testing.T) {
	good1, good2, broken := peerServer(t, 9000), peerServer(t, 9000), brokenPeer(t)
	peers := func() ([]string, bool) { return []string{good1, good2, broken}, true }

	p := newProber(peers, 0, nil)
	p.round(context.Background())
	got := *p.ratios.Load()
	want := map[string]float64{probes.ProbeCrossNodePod: 2.0 / 3, probes.ProbeDNS: 0.5, probes.ProbeLargePayload: 1}
	for k, v := range want {
		if g, ok := got[k]; !ok || g != v {
			t.Errorf("ratio %s = %v (%v), want %v", k, g, ok, v)
		}
	}

	// The large payload from the broken peer fails; so does one of the wrong size.
	p = newProber(peers, 2, nil)
	p.round(context.Background())
	if g := (*p.ratios.Load())[probes.ProbeLargePayload]; g != 0 {
		t.Errorf("large_payload from a broken peer = %v, want 0", g)
	}
	p = newProber(func() ([]string, bool) { return []string{peerServer(t, 100)}, true }, 0, nil)
	p.round(context.Background())
	if g := (*p.ratios.Load())[probes.ProbeLargePayload]; g != 0 {
		t.Errorf("large_payload of the wrong size = %v, want 0", g)
	}
}

func TestProberBeforeFirstPut(t *testing.T) {
	p := newProber(func() ([]string, bool) { return nil, false }, 0, func(c *ProberConfig) {
		c.DNSNames = []string{"kubernetes.default.svc.cluster.local", "empty.example", "slow.example"}
		c.Timeout = 100 * time.Millisecond
	})
	start := time.Now()
	p.round(context.Background())
	if d := time.Since(start); d > 3*time.Second {
		t.Fatalf("round took %v; the slow lookup should time out", d)
	}
	got := *p.ratios.Load()
	if len(got) != 1 || got[probes.ProbeDNS] != 1.0/3 {
		t.Fatalf("ratios before the first PUT = %v, want only dns = 1/3", got)
	}
}

func TestProberDisabledProbes(t *testing.T) {
	good := peerServer(t, 9000)
	p := newProber(func() ([]string, bool) { return []string{good}, true }, 0, func(c *ProberConfig) {
		c.CrossNode, c.DNS, c.LargePayload = false, false, false
	})
	p.round(context.Background())
	if got := *p.ratios.Load(); len(got) != 0 {
		t.Fatalf("ratios with every probe disabled = %v", got)
	}
	for _, f := range p.Families() {
		if len(f.Samples) != 0 {
			t.Errorf("%s has samples with every probe disabled", f.Name)
		}
	}
}

// TestCanaryMetricsParseInTheAgent serves a probed canary's /metrics and parses it with the
// agent's scraper, so the two ends of the canary channel agree.
func TestCanaryMetricsParseInTheAgent(t *testing.T) {
	good := peerServer(t, 9000)
	p := newProber(func() ([]string, bool) { return []string{good}, true }, 0, nil)
	p.round(context.Background())
	s := newServer(t, func(o *Options) { o.Metrics = p.Families })
	rec := serve(s.Handler(), request{method: http.MethodGet, target: "/metrics"})
	if rec.Code != http.StatusOK {
		t.Fatalf("GET /metrics = %d", rec.Code)
	}
	body := rec.Body.String()
	for _, want := range []string{
		`kubepulse_probe_success_ratio{node="worker-2",probe="cross_node_pod",source="canary"} 1`,
		`kubepulse_probe_success_ratio{node="worker-2",probe="dns",source="canary"} 0.5`,
		`kubepulse_probe_latency_seconds_count{node="worker-2",probe="cross_node_pod"} 1`,
		`kubepulse_canary_peers 0`,
	} {
		if !strings.Contains(body, want+"\n") {
			t.Errorf("/metrics lacks %q:\n%s", want, body)
		}
	}
	res, err := probes.ParseCanaryMetrics(strings.NewReader(body))
	if err != nil {
		t.Fatalf("agent-side parse: %v", err)
	}
	if res.Ratios[probes.ProbeCrossNodePod] != 1 || res.Ratios[probes.ProbeDNS] != 0.5 || res.Ratios[probes.ProbeLargePayload] != 1 {
		t.Errorf("agent parsed ratios %v", res.Ratios)
	}
	if h := res.Latency[probes.ProbeCrossNodePod]; h == nil || h.Count != 1 {
		t.Errorf("agent parsed cross_node_pod latency %+v", h)
	}
}

func TestPeerTargets(t *testing.T) {
	s := newServer(t, nil)
	targets := PeerTargets(s, 8080)
	if got, ok := targets(); ok || got != nil {
		t.Fatalf("before the first PUT: %v %v", got, ok)
	}
	serve(s.Handler(), putPeers(`{"peers": ["10.244.1.5", "fd00::7"]}`))
	got, ok := targets()
	if !ok || len(got) != 2 || got[0] != "10.244.1.5:8080" || got[1] != "[fd00::7]:8080" {
		t.Fatalf("targets = %v %v", got, ok)
	}
}

// TestProberCountsFailuresByReason checks the canary's failure counters after a round with a broken
// peer and a failing lookup, and that no label carries a peer address.
func TestProberCountsFailuresByReason(t *testing.T) {
	bad := brokenPeer(t)
	p := newProber(func() ([]string, bool) { return []string{bad}, true }, 0, nil)
	p.round(context.Background())
	var text strings.Builder
	if err := metrics.WriteText(&text, p.Families()); err != nil {
		t.Fatal(err)
	}
	body := text.String()
	if !strings.Contains(body, `kubepulse_probe_attempts_total{node="worker-2",probe="cross_node_pod",source="canary"} 1`+"\n") {
		t.Errorf("no attempt counted:\n%s", body)
	}
	for _, line := range strings.Split(body, "\n") {
		if strings.HasPrefix(line, "kubepulse_probe_failures_total") && strings.Contains(line, bad) {
			t.Errorf("peer address in a label: %s", line)
		}
	}
	_, fails := p.tracker.Counts(probes.ProbeCrossNodePod)
	var total uint64
	for _, n := range fails {
		total += n
	}
	if total != 1 {
		t.Errorf("failures for the broken peer = %v, want exactly 1", fails)
	}
}
