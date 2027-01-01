package main

import (
	"bytes"
	"context"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/kubernetes/fake"
	"k8s.io/client-go/rest"

	"kubepulse.example.io/agent/internal/config"
	"kubepulse.example.io/agent/internal/facts"
	"kubepulse.example.io/agent/internal/health"
	"kubepulse.example.io/agent/internal/kube"
	"kubepulse.example.io/agent/internal/kube/kubetest"
	"kubepulse.example.io/agent/internal/logtpl"
	"kubepulse.example.io/agent/internal/metrics"
	"kubepulse.example.io/agent/internal/report"
	"kubepulse.example.io/agent/internal/version"
)

func discard() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

func testConfig() config.Agent {
	return config.Agent{
		NodeName: "worker-1", PodNamespace: "kubepulse-agent",
		HeartbeatSeconds: 1, ReportSeconds: 10, MetricsAddr: "127.0.0.1:0",
		HostRoot: "/nonexistent-host-root", FactsIntervalMinutes: 10,
		FactsReadKubeletConfig: true, FactsReadStaticPods: true,
		CanaryEnabled: true, CanaryPort: 8080, CanarySelector: config.DefaultCanarySelector,
		Probes: config.Probes{CrossNodeEnabled: true, IntervalSeconds: 1, TimeoutMs: 100},
	}
}

// fakeClients returns clients backed by fakes holding the Node worker-1.
func fakeClients() (*kube.Clients, *fake.Clientset) {
	node := kubetest.Node("worker-1", "uid-1", corev1.NodeSystemInfo{
		ContainerRuntimeVersion: "containerd://2.1.4", KubeletVersion: "v1.31.4",
	})
	cs := fake.NewClientset(node)
	return &kube.Clients{
		Core: cs.CoreV1(), Dynamic: kubetest.NewDynamic(),
		HeartbeatCoordination: cs.CoordinationV1(), HeartbeatCore: cs.CoreV1(),
	}, cs
}

func TestHandler(t *testing.T) {
	var ready health.Readiness
	clients, _ := fakeClients()
	a := newAgent(testConfig(), clients, discard())
	h := newHandler(&ready, a.gather, discard())
	get := func(method, path string) *httptest.ResponseRecorder {
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, httptest.NewRequestWithContext(context.Background(), method, path, nil))
		return rec
	}

	if rec := get(http.MethodGet, "/healthz"); rec.Code != http.StatusOK {
		t.Errorf("GET /healthz = %d, want 200", rec.Code)
	}
	if rec := get(http.MethodGet, "/readyz"); rec.Code != http.StatusServiceUnavailable {
		t.Errorf("GET /readyz before ready = %d, want 503", rec.Code)
	}
	ready.Set(true)
	if rec := get(http.MethodGet, "/readyz"); rec.Code != http.StatusOK {
		t.Errorf("GET /readyz when ready = %d, want 200", rec.Code)
	}

	rec := get(http.MethodGet, "/metrics")
	if rec.Code != http.StatusOK {
		t.Fatalf("GET /metrics = %d, want 200", rec.Code)
	}
	if got := rec.Header().Get("Content-Type"); got != metrics.ContentType {
		t.Errorf("Content-Type %q, want %q", got, metrics.ContentType)
	}
	for _, want := range []string{
		`kubepulse_agent_build_info{version="` + version.Version + `",commit="` + version.Commit + `"} 1` + "\n",
		`kubepulse_agent_heartbeat_failures_total{node="worker-1"} 0` + "\n",
	} {
		if !strings.Contains(rec.Body.String(), want) {
			t.Errorf("/metrics lacks %q:\n%s", want, rec.Body.String())
		}
	}

	if rec := get(http.MethodPost, "/metrics"); rec.Code != http.StatusMethodNotAllowed {
		t.Errorf("POST /metrics = %d, want 405", rec.Code)
	}
	if rec := get(http.MethodGet, "/"); rec.Code != http.StatusNotFound {
		t.Errorf("GET / = %d, want 404", rec.Code)
	}
}

func TestServeLifecycle(t *testing.T) {
	ln, err := (&net.ListenConfig{}).Listen(context.Background(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	var logs syncBuffer
	logger := slog.New(slog.NewJSONHandler(&logs, nil))
	clients, cs := fakeClients()
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- serve(ctx, ln, logger, newAgent(testConfig(), clients, logger)) }()

	client := &http.Client{Timeout: 5 * time.Second}
	status := func(path string) int {
		req, err := http.NewRequestWithContext(context.Background(), http.MethodGet, "http://"+ln.Addr().String()+path, nil)
		if err != nil {
			t.Fatalf("new request: %v", err)
		}
		resp, err := client.Do(req)
		if err != nil {
			t.Fatalf("GET %s: %v", path, err)
		}
		_ = resp.Body.Close()
		return resp.StatusCode
	}
	waitFor(t, "ready after the first heartbeat", func() bool { return status("/readyz") == http.StatusOK })
	for _, path := range []string{"/healthz", "/metrics"} {
		if code := status(path); code != http.StatusOK {
			t.Errorf("GET %s = %d, want 200", path, code)
		}
	}

	// The control channel: a Lease, a NodeFacts and a NodeReport for this node.
	waitFor(t, "heartbeat Lease", func() bool {
		_, err := cs.CoordinationV1().Leases("kubepulse-agent").Get(ctx, "kubepulse-agent-worker-1", metav1.GetOptions{})
		return err == nil
	})
	dyn := clients.Dynamic
	waitFor(t, "NodeFacts", func() bool {
		_, err := dyn.Resource(kube.NodeFactsResource).Get(ctx, "worker-1", metav1.GetOptions{})
		return err == nil
	})
	waitFor(t, "NodeReport", func() bool {
		_, err := dyn.Resource(kube.NodeReportResource).Get(ctx, "worker-1", metav1.GetOptions{})
		return err == nil
	})

	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatalf("serve: %v", err)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("serve did not stop after cancellation")
	}
	if !strings.Contains(logs.String(), `"running":["heartbeat","facts","window","report","peers","peers-zones","peers-push","probes"]`) ||
		!strings.Contains(logs.String(), `"log_templates_enabled":false`) {
		t.Errorf("logs do not list the running and pending sub-systems:\n%s", logs.String())
	}
}

func TestCanaryDisabledSkipsCanarySubsystems(t *testing.T) {
	cfg := testConfig()
	cfg.CanaryEnabled = false
	clients, _ := fakeClients()
	a := newAgent(cfg, clients, discard())
	if a.peers != nil || a.pusher != nil || a.probes != nil {
		t.Fatal("canary sub-systems built although canary.enabled is false")
	}
	var names []string
	for _, s := range a.subsystems() {
		names = append(names, s.name)
	}
	if strings.Join(names, ",") != "heartbeat,facts,window,report" {
		t.Errorf("sub-systems = %v", names)
	}
	if a.reportProbes() != nil {
		t.Error("probe ratios reported without probes")
	}
	for _, f := range a.gather() {
		if strings.Contains(f.Name, "probe") || strings.Contains(f.Name, "peer") {
			t.Errorf("family %s exported without the canary", f.Name)
		}
	}
}

// TestLargeClusterWiring: the mode setting reaches the heartbeat, the reporter, the peers watcher
// and /metrics, and mode off leaves the zone reader out.
func TestLargeClusterWiring(t *testing.T) {
	cfg := testConfig()
	cfg.HeartbeatSeconds, cfg.ReportSeconds = 10, 60
	cfg.LargeCluster = config.LargeCluster{Mode: "auto", AutoThresholdNodes: 500, MaxLeaseWritesPerSecond: 100, SameZonePeers: 16, CrossZonePeers: 16}
	clients, _ := fakeClients()
	a := newAgent(cfg, clients, discard())
	if a.zones == nil {
		t.Fatal("no zone reader in auto mode")
	}
	if sel := a.selectPeers(10); sel.Sample {
		t.Error("sampling at 10 nodes")
	}
	sel := a.selectPeers(5000)
	if !sel.Sample || sel.SameZone != 16 || sel.CrossZone != 16 {
		t.Errorf("selection at 5,000 nodes = %+v, want the 16/16 sample", sel)
	}
	if got := a.large.Heartbeat(); got != 56*time.Second {
		t.Errorf("heartbeat at 5,000 nodes = %v, want 56s", got)
	}
	var b strings.Builder
	if err := metrics.WriteText(&b, a.gather()); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	for _, want := range []string{
		`kubepulse_agent_large_cluster{node="worker-1"} 1`,
		`kubepulse_agent_cluster_nodes{node="worker-1"} 5000`,
		`kubepulse_agent_heartbeat_interval_seconds{node="worker-1"} 56`,
	} {
		if !strings.Contains(b.String(), want) {
			t.Errorf("exposition lacks %q", want)
		}
	}

	cfg.LargeCluster.Mode = "off"
	off := newAgent(cfg, clients, discard())
	if off.zones != nil {
		t.Error("zone reader built with large-cluster mode off")
	}
	if sel := off.selectPeers(5000); sel.Sample || off.large.Heartbeat() != 10*time.Second {
		t.Errorf("mode off at 5,000 nodes: sample %v, heartbeat %v", sel.Sample, off.large.Heartbeat())
	}
	for _, s := range off.subsystems() {
		if s.name == "peers-zones" {
			t.Error("peers-zones runs with large-cluster mode off")
		}
	}
}

func TestReportInputs(t *testing.T) {
	clients, _ := fakeClients()
	a := newAgent(testConfig(), clients, discard())
	if a.reportWindow() != nil {
		t.Error("window reported before the first observation")
	}
	if a.reportProbes() != nil {
		t.Error("probes reported before the first round")
	}
	at := time.Date(2026, 12, 15, 10, 0, 0, 0, time.UTC)
	a.observe(facts.Observation{Time: at, Unschedulable: true, KubeletVersion: "v1.31.4", BootID: "b1"})
	w := a.reportWindow()
	if w == nil || !w.Active || len(w.Reasons) != 1 || w.Reasons[0] != "cordoned" {
		t.Fatalf("window = %+v, want active and cordoned", w)
	}
	if w.Since == "" {
		t.Error("an active window has no since")
	}
	if tg := a.targets(); tg.Local != "" || len(tg.Remote) != 0 {
		t.Errorf("targets before the canary informer synced = %+v", tg)
	}
}

func TestSuperviseRestartsAfterPanic(t *testing.T) {
	old := restartDelay
	restartDelay = time.Millisecond
	defer func() { restartDelay = old }()

	var runs atomic.Int32
	ctx, cancel := context.WithCancel(context.Background())
	var wg sync.WaitGroup
	supervise(ctx, &wg, discard(), "flaky", func(ctx context.Context) {
		if runs.Add(1) < 3 {
			panic("boom")
		}
		<-ctx.Done()
	})
	waitFor(t, "third run", func() bool { return runs.Load() >= 3 })
	cancel()
	wg.Wait()
}

func TestRunExitCodes(t *testing.T) {
	busy, err := (&net.ListenConfig{}).Listen(context.Background(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	defer func() { _ = busy.Close() }()
	free, err := (&net.ListenConfig{}).Listen(context.Background(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	freeAddr := free.Addr().String()
	_ = free.Close()

	old := newRESTConfig
	newRESTConfig = func() (*rest.Config, error) { return nil, rest.ErrNotInCluster }
	defer func() { newRESTConfig = old }()

	env := func(vars map[string]string) func(string) string {
		return func(k string) string { return vars[k] }
	}
	tests := []struct {
		name       string
		args       []string
		env        map[string]string
		want       int
		wantStderr string
	}{
		{name: "help", args: []string{"-h"}, want: exitOK, wantStderr: "Usage of kubepulse-agent"},
		{name: "missing node name", want: exitUsage, wantStderr: "node name is required"},
		{name: "bad flag", args: []string{"--bogus"}, env: map[string]string{"NODE_NAME": "worker-1"}, want: exitUsage},
		{
			name: "metrics address in use",
			args: []string{"--metrics-addr=" + busy.Addr().String()},
			env:  map[string]string{"NODE_NAME": "worker-1", "HOST_IP": "10.0.0.5"},
			want: exitFailure, wantStderr: "cannot listen on the metrics address",
		},
		{
			name: "not running in a cluster",
			args: []string{"--metrics-addr=" + freeAddr},
			env:  map[string]string{"NODE_NAME": "worker-1", "HOST_IP": "10.0.0.5"},
			want: exitFailure, wantStderr: "no in-cluster API configuration",
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			var stderr bytes.Buffer
			if got := run(context.Background(), tc.args, env(tc.env), &stderr); got != tc.want {
				t.Fatalf("run = %d, want %d; stderr:\n%s", got, tc.want, stderr.String())
			}
			if !strings.Contains(stderr.String(), tc.wantStderr) {
				t.Errorf("stderr lacks %q:\n%s", tc.wantStderr, stderr.String())
			}
		})
	}
}

func TestFactsCondition(t *testing.T) {
	clients, _ := fakeClients()
	a := newAgent(testConfig(), clients, discard())
	got := a.factsCondition()
	if len(got) != 1 || got[0].Type != "FactsPublished" || got[0].Status != "Unknown" || got[0].Reason != "Pending" {
		t.Errorf("factsCondition before the first attempt = %+v", got)
	}
}

// syncBuffer is a bytes.Buffer safe for concurrent writers.
type syncBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *syncBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

func waitFor(t *testing.T, what string, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(10 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatalf("%s: not reached within 10s", what)
		}
		time.Sleep(5 * time.Millisecond)
	}
}

func TestLogMinerWiring(t *testing.T) {
	cfg := testConfig()
	clients, _ := fakeClients()
	a := newAgent(cfg, clients, discard())
	if a.logtpl != nil || a.reportLogTemplates() != nil {
		t.Fatal("log mining built although agent.logTemplates.enabled is false")
	}
	for _, s := range a.subsystems() {
		if s.name == "logtpl" {
			t.Fatal("logtpl listed while disabled")
		}
	}

	cfg.LogTemplates = config.LogTemplates{
		Enabled: true, Paths: []string{"/var/log/pods"}, MaxTemplatesPerContainer: 10, SimilarityThreshold: 0.5,
		Depth: 4, Redact: config.RedactClasses, MaxLinesPerSecond: 100, MaxOpenFiles: 4,
	}
	cfg.StateDir = t.TempDir()
	a = newAgent(cfg, clients, discard())
	if a.logtpl == nil {
		t.Fatal("log mining not built")
	}
	names := []string{}
	for _, s := range a.subsystems() {
		names = append(names, s.name)
	}
	if names[len(names)-1] != "logtpl" {
		t.Errorf("logtpl must start last, got %v", names)
	}
	if a.reportLogTemplates() != nil {
		t.Error("the report section must wait for the first scan")
	}
}

func TestLogTemplatesSectionCarriesTheRestarts(t *testing.T) {
	at := time.Date(2027, 1, 1, 12, 0, 0, 0, time.FixedZone("somewhere", 5*3600))
	got := logTemplatesSection(&logtpl.Summary{BeforeRestart: []logtpl.Restart{{
		Namespace: "shop", Pod: "web-1", Container: "web", At: at,
		Lines: []logtpl.Line{{Level: "unknown", Text: "connecting"}, {Level: "error", Text: "password missing"}},
	}}})
	want := report.LogRestart{
		Namespace: "shop", Pod: "web-1", Container: "web", At: "2027-01-01T07:00:00Z",
		Lines: []report.LogLine{{Level: "unknown", Text: "connecting"}, {Level: "error", Text: "password missing"}},
	}
	if len(got.BeforeRestart) != 1 || !reflect.DeepEqual(got.BeforeRestart[0], want) {
		t.Errorf("restarts = %+v, want %+v", got.BeforeRestart, want)
	}
	if empty := logTemplatesSection(&logtpl.Summary{}); empty.BeforeRestart != nil {
		t.Errorf("no restart must leave the field out, got %+v", empty.BeforeRestart)
	}
}
