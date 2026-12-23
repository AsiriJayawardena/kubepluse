package storeaddr

import (
	"bytes"
	"context"
	"errors"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/client-go/kubernetes/fake"
	clienttesting "k8s.io/client-go/testing"
	testingclock "k8s.io/utils/clock/testing"

	"kubepulse.example.io/agent/internal/metrics"
)

const node = "worker-1"

func discard() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

// addressFile writes content to a file in a temporary directory and returns its path.
func addressFile(t *testing.T, content string) string {
	t.Helper()
	p := filepath.Join(t.TempDir(), "remote-write-url")
	if err := os.WriteFile(p, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}
	return p
}

func exposition(t *testing.T, w *Watcher) string {
	t.Helper()
	var b strings.Builder
	if err := metrics.WriteText(&b, w.Families()); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	return b.String()
}

func TestWatcherAddressMetric(t *testing.T) {
	tests := []struct {
		name    string
		content string
		want    []string
	}{
		{"service", "http://10.96.12.34:8428/api/v1/write", []string{
			`kubepulse_agent_remote_write_address{node="worker-1",mode="service"} 1`,
			`kubepulse_agent_remote_write_address{node="worker-1",mode="dns"} 0`,
		}},
		{"dns", dnsURL, []string{
			`kubepulse_agent_remote_write_address{node="worker-1",mode="service"} 0`,
			`kubepulse_agent_remote_write_address{node="worker-1",mode="dns"} 1`,
		}},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			w := NewWatcher(WatcherConfig{File: addressFile(t, tc.content), NodeName: node, Logger: discard()})
			if w.Checks() {
				t.Error("Checks() without a Service")
			}
			out := exposition(t, w)
			for _, want := range tc.want {
				if !strings.Contains(out, want+"\n") {
					t.Errorf("exposition lacks %q:\n%s", want, out)
				}
			}
			if strings.Contains(out, "_stale") {
				t.Errorf("stale metric exported without a Service to check:\n%s", out)
			}
		})
	}
}

func TestWatcherMissingFile(t *testing.T) {
	var logs bytes.Buffer
	w := NewWatcher(WatcherConfig{
		File: filepath.Join(t.TempDir(), "absent"), NodeName: node,
		Services: fake.NewClientset().CoreV1(), Namespace: ns, Name: name,
		Logger: slog.New(slog.NewJSONHandler(&logs, nil)),
	})
	if fams := w.Families(); len(fams) != 0 {
		t.Errorf("families without the file: %v", fams)
	}
	if w.Checks() {
		t.Error("Checks() without the file")
	}
	if !strings.Contains(logs.String(), "remote-write address file") {
		t.Errorf("no warning about the missing file:\n%s", logs.String())
	}
}

type checkFixture struct {
	cs    *fake.Clientset
	clock *testingclock.FakeClock
	w     *Watcher
	logs  *syncBuffer
}

func newCheckFixture(t *testing.T, content string, objects ...runtime.Object) *checkFixture {
	t.Helper()
	cs := fake.NewClientset(objects...)
	fc := testingclock.NewFakeClock(time.Date(2026, 12, 23, 10, 0, 0, 0, time.UTC))
	logs := &syncBuffer{}
	w := NewWatcher(WatcherConfig{
		File: addressFile(t, content), NodeName: node,
		Services: cs.CoreV1(), Namespace: ns, Name: name,
		Clock: fc, Rand: func() float64 { return 0.5 },
		RestartHint: "kubectl -n kubepulse-agent rollout restart daemonset/kubepulse-agent",
		Logger:      slog.New(slog.NewJSONHandler(logs, nil)),
	})
	if !w.Checks() {
		t.Fatal("Checks() is false with a file and a Service")
	}
	return &checkFixture{cs: cs, clock: fc, w: w, logs: logs}
}

func (f *checkFixture) stale(t *testing.T) string {
	t.Helper()
	for _, line := range strings.Split(exposition(t, f.w), "\n") {
		if strings.HasPrefix(line, "kubepulse_agent_remote_write_address_stale{") {
			return line
		}
	}
	t.Fatal("no stale sample")
	return ""
}

const (
	staleZero = `kubepulse_agent_remote_write_address_stale{node="worker-1"} 0`
	staleOne  = `kubepulse_agent_remote_write_address_stale{node="worker-1"} 1`
)

func TestWatcherCheck(t *testing.T) {
	ipURL := "http://10.96.12.34:8428/api/v1/write"
	tests := []struct {
		name      string
		content   string
		objects   []runtime.Object
		wantStale bool
	}{
		{"same ClusterIP", ipURL, []runtime.Object{service("10.96.12.34", 8428)}, false},
		{"recreated with another ClusterIP", ipURL, []runtime.Object{service("10.96.99.1", 8428)}, true},
		{"Service gone", ipURL, nil, true},
		{"now headless", ipURL, []runtime.Object{service(corev1.ClusterIPNone, 8428)}, true},
		{"port no longer served", ipURL, []runtime.Object{service("10.96.12.34", 9090)}, true},
		{"DNS file, Service usable now", dnsURL, []runtime.Object{service("10.96.12.34", 8428)}, true},
		{"DNS file, Service headless", dnsURL, []runtime.Object{service(corev1.ClusterIPNone, 8428)}, false},
		{"DNS file, Service gone", dnsURL, nil, false},
		{"IPv6 match", "http://[fd00::1a2b]:8428/api/v1/write", []runtime.Object{service("fd00:0::1a2b", 8428)}, false},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			f := newCheckFixture(t, tc.content, tc.objects...)
			if got := f.stale(t); got != staleZero {
				t.Errorf("before the first check: %s, want 0", got)
			}
			f.w.check(context.Background())
			want := staleZero
			if tc.wantStale {
				want = staleOne
			}
			if got := f.stale(t); got != want {
				t.Errorf("after the check: %s, want %s", got, want)
			}
			warned := strings.Contains(f.logs.String(), "restart the agent pods")
			if warned != tc.wantStale {
				t.Errorf("restart warning logged = %v, want %v:\n%s", warned, tc.wantStale, f.logs.String())
			}
			if strings.Contains(f.logs.String(), "10.96.") || strings.Contains(f.logs.String(), "fd00") {
				t.Errorf("an address was logged at info level:\n%s", f.logs.String())
			}
		})
	}
}

// TestWatcherCheckTransitions: the warning is logged once per change to stale, the recovery once,
// and a failed lookup keeps the last value.
func TestWatcherCheckTransitions(t *testing.T) {
	f := newCheckFixture(t, "http://10.96.12.34:8428/api/v1/write", service("10.96.99.1", 8428))
	ctx := context.Background()
	f.w.check(ctx)
	f.w.check(ctx)
	if n := strings.Count(f.logs.String(), "restart the agent pods"); n != 1 {
		t.Errorf("restart warning logged %d times over two stale checks, want 1", n)
	}
	if !strings.Contains(f.logs.String(), "rollout restart daemonset/kubepulse-agent") {
		t.Errorf("the warning lacks the restart hint:\n%s", f.logs.String())
	}

	// A failing API keeps the stale value and logs the reason once.
	f.cs.PrependReactor("get", "services", func(clienttesting.Action) (bool, runtime.Object, error) {
		return true, nil, apierrors.NewForbidden(svcGR, name, errors.New("denied"))
	})
	f.w.check(ctx)
	f.w.check(ctx)
	if got := f.stale(t); got != staleOne {
		t.Errorf("after failed lookups: %s, want the last value 1", got)
	}
	if n := strings.Count(f.logs.String(), `"reason":"forbidden"`); n != 1 {
		t.Errorf("lookup failure logged %d times, want once:\n%s", n, f.logs.String())
	}

	// The Service is put back with the old address: fresh again, logged once.
	f.cs.ReactionChain = f.cs.ReactionChain[1:]
	if err := f.cs.Tracker().Update(svcGVR, service("10.96.12.34", 8428), ns); err != nil {
		t.Fatalf("update Service: %v", err)
	}
	f.w.check(ctx)
	if got := f.stale(t); got != staleZero {
		t.Errorf("after the Service matches again: %s, want 0", got)
	}
	if !strings.Contains(f.logs.String(), "matches the metrics store's Service again") {
		t.Errorf("no recovery line:\n%s", f.logs.String())
	}
}

// TestWatcherRun: checks happen on the jittered interval of the fake clock, and Run returns when
// the context ends.
func TestWatcherRun(t *testing.T) {
	f := newCheckFixture(t, "http://10.96.12.34:8428/api/v1/write", service("10.96.12.34", 8428))
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { f.w.Run(ctx); close(done) }()

	gets := func() int {
		n := 0
		for _, a := range f.cs.Actions() {
			if a.GetVerb() == "get" && a.GetResource().Resource == "services" {
				n++
			}
		}
		return n
	}
	waitFor(t, "the first timer", f.clock.HasWaiters)
	if gets() != 0 {
		t.Fatal("checked before the first interval: the init container has just resolved it")
	}
	// Rand 0.5 gives exactly the interval: 10 minutes.
	f.clock.Step(CheckInterval - time.Second)
	time.Sleep(10 * time.Millisecond)
	if gets() != 0 {
		t.Fatal("checked before the interval")
	}
	f.clock.Step(time.Second)
	waitFor(t, "the first check", func() bool { return gets() == 1 })
	waitFor(t, "the second timer", f.clock.HasWaiters)

	// The Service is recreated with a new ClusterIP; the next check marks the address stale.
	if err := f.cs.Tracker().Update(svcGVR, service("10.96.99.1", 8428), ns); err != nil {
		t.Fatalf("update Service: %v", err)
	}
	f.clock.Step(CheckInterval)
	waitFor(t, "the stale mark", func() bool { return f.stale(t) == staleOne })

	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not return after cancellation")
	}
}

// TestWatcherNoChecksForURLsTheRuleKeeps: a DNS file the rule never rewrites for the configured
// Service (https, another host) cannot go stale, so it is not checked and makes no API calls.
func TestWatcherNoChecksForURLsTheRuleKeeps(t *testing.T) {
	for _, content := range []string{
		"https://kubepulse-vm.kubepulse-system.svc:8428/api/v1/write",
		"http://prometheus.monitoring.svc:9090/api/v1/write",
	} {
		cs := fake.NewClientset(service("10.96.12.34", 8428))
		w := NewWatcher(WatcherConfig{
			File: addressFile(t, content), NodeName: node,
			Services: cs.CoreV1(), Namespace: ns, Name: name, Logger: discard(),
		})
		if w.Checks() {
			t.Errorf("%s: Checks() is true", content)
		}
		out := exposition(t, w)
		if strings.Contains(out, "_stale") || !strings.Contains(out, `mode="dns"} 1`) {
			t.Errorf("%s: exposition:\n%s", content, out)
		}
	}
}

// TestWatcherCheckRetriesTransientErrors: a check that fails twice with a refused connection and
// then answers updates the flag in the same check.
func TestWatcherCheckRetriesTransientErrors(t *testing.T) {
	fastRetry(t)
	f := newCheckFixture(t, "http://10.96.12.34:8428/api/v1/write", service("10.96.99.1", 8428))
	calls := 0
	f.cs.PrependReactor("get", "services", func(clienttesting.Action) (bool, runtime.Object, error) {
		calls++
		if calls <= 2 {
			return true, nil, refused()
		}
		return false, nil, nil
	})
	f.w.check(context.Background())
	if got := f.stale(t); got != staleOne || calls != 3 {
		t.Errorf("after %d requests: %s, want stale after 3", calls, got)
	}
}

// TestWatcherCheckSurvivesAPanic: a panic in the request is recovered (it would end the agent).
func TestWatcherCheckSurvivesAPanic(t *testing.T) {
	f := newCheckFixture(t, "http://10.96.12.34:8428/api/v1/write", service("10.96.12.34", 8428))
	f.cs.PrependReactor("get", "services", func(clienttesting.Action) (bool, runtime.Object, error) {
		panic("boom")
	})
	f.w.check(context.Background())
	if got := f.stale(t); got != staleZero {
		t.Errorf("after a panicking lookup: %s, want the last value 0", got)
	}
	if !strings.Contains(f.logs.String(), `"reason":"panic"`) {
		t.Errorf("no panic reason logged:\n%s", f.logs.String())
	}
}

// TestWatcherRunWithoutChecks returns only when the context ends, so the supervisor does not
// restart it in a loop.
func TestWatcherRunWithoutChecks(t *testing.T) {
	w := NewWatcher(WatcherConfig{File: addressFile(t, dnsURL), NodeName: node, Logger: discard()})
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { w.Run(ctx); close(done) }()
	select {
	case <-done:
		t.Fatal("Run returned before the context ended")
	case <-time.After(20 * time.Millisecond):
	}
	cancel()
	<-done
}

func TestJitterBounds(t *testing.T) {
	for _, r := range []float64{0, 0.25, 0.5, 0.999999} {
		w := NewWatcher(WatcherConfig{File: addressFile(t, dnsURL), NodeName: node, Rand: func() float64 { return r }, Logger: discard()})
		got := w.wait()
		if got < CheckInterval*9/10 || got > CheckInterval*11/10 {
			t.Errorf("wait with rand %v = %v, outside [0.9, 1.1] x %v", r, got, CheckInterval)
		}
	}
}

var svcGVR = corev1.SchemeGroupVersion.WithResource("services")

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
	deadline := time.Now().Add(5 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatalf("%s: not reached within 5s", what)
		}
		time.Sleep(time.Millisecond)
	}
}
