package probes

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"sync"
	"testing"
	"time"

	clocktesting "k8s.io/utils/clock/testing"

	"kubepulse.example.io/agent/internal/metrics"
)

type syncBuffer struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (s *syncBuffer) Write(p []byte) (int, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.b.Write(p)
}

func (s *syncBuffer) lines() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := strings.Split(strings.TrimSpace(s.b.String()), "\n")
	if len(out) == 1 && out[0] == "" {
		return nil
	}
	return out
}

func TestClassify(t *testing.T) {
	refused := func() error {
		l, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
		if err != nil {
			t.Fatal(err)
		}
		addr := l.Addr().String()
		_ = l.Close()
		_, _, err = Get2(addr)
		return err
	}()
	cases := []struct {
		name string
		err  error
		want string
	}{
		{"deadline", context.DeadlineExceeded, ReasonTimeout},
		{"wrapped deadline", fmt.Errorf("get: %w", context.DeadlineExceeded), ReasonTimeout},
		{"net timeout", &net.OpError{Op: "dial", Err: timeoutError{}}, ReasonTimeout},
		{"dns timeout", &net.DNSError{Err: "i/o timeout", IsTimeout: true}, ReasonTimeout},
		{"nxdomain", &net.DNSError{Err: "no such host", IsNotFound: true}, ReasonDNS},
		{"no addresses", ErrNoAddresses, ReasonDNS},
		{"status", &HTTPStatusError{Code: 503}, ReasonHTTPStatus},
		{"wrapped status", fmt.Errorf("x: %w", &HTTPStatusError{Code: 500}), ReasonHTTPStatus},
		{"refused text", errors.New("dial tcp 10.0.0.1:80: connect: connection refused"), ReasonRefused},
		{"real refused", refused, ReasonRefused},
		{"body", errors.New("body of 3 bytes, want 2"), ReasonOther},
		{"nil", nil, ReasonOther},
	}
	for _, c := range cases {
		if got := Classify(c.err); got != c.want {
			t.Errorf("%s: Classify = %q, want %q (err %v)", c.name, got, c.want, c.err)
		}
	}
}

type timeoutError struct{}

func (timeoutError) Error() string   { return "i/o timeout" }
func (timeoutError) Timeout() bool   { return true }
func (timeoutError) Temporary() bool { return true }

// Get2 does one probe of addr's /ok, for tests that need a real network error.
func Get2(addr string) (time.Duration, string, error) {
	d, err := Get(context.Background(), NewClient(), "http://"+addr+"/ok", time.Second, -1)
	return d, addr, err
}

func newTestTracker() (*Tracker, *clocktesting.FakeClock, *syncBuffer) {
	buf := &syncBuffer{}
	clk := clocktesting.NewFakeClock(time.Date(2026, 12, 19, 10, 0, 0, 0, time.UTC))
	logger := slog.New(slog.NewJSONHandler(buf, nil))
	return NewTracker("canary", logger, clk), clk, buf
}

// failingRound runs one round of n probes that fail with err and records it.
func failingRound(tr *Tracker, probe string, n int, err error) {
	rec := tr.Begin(probe, 2*time.Second)
	fn := rec.Wrap(func(context.Context, string) (time.Duration, error) { return 0, err })
	targets := make([]string, n)
	for i := range targets {
		targets[i] = fmt.Sprintf("10.1.0.%d:8080", i+1)
	}
	r := Fanout(context.Background(), targets, 0, 4, time.Now().Add(time.Hour), time.Now, fn, nil)
	rec.End(r)
}

func TestTrackerCountsReasons(t *testing.T) {
	tr, _, _ := newTestTracker()
	failingRound(tr, ProbeDNS, 3, &net.DNSError{Err: "i/o timeout", IsTimeout: true})
	failingRound(tr, ProbeDNS, 2, &net.DNSError{Err: "no such host", IsNotFound: true})
	failingRound(tr, ProbeCrossNodePod, 4, &HTTPStatusError{Code: 500})
	failingRound(tr, ProbeCrossNodePod, 1, errors.New("boom"))

	att, fails := tr.Counts(ProbeDNS)
	if att != 5 || fails[ReasonTimeout] != 3 || fails[ReasonDNS] != 2 || fails[ReasonOther] != 0 {
		t.Errorf("dns: attempts %d failures %v", att, fails)
	}
	att, fails = tr.Counts(ProbeCrossNodePod)
	if att != 5 || fails[ReasonHTTPStatus] != 4 || fails[ReasonOther] != 1 {
		t.Errorf("cross_node_pod: attempts %d failures %v", att, fails)
	}

	var text strings.Builder
	if err := metrics.WriteText(&text, tr.Families("worker-1")); err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{
		`kubepulse_probe_attempts_total{node="worker-1",probe="dns",source="canary"} 5`,
		`kubepulse_probe_failures_total{node="worker-1",probe="dns",source="canary",reason="timeout"} 3`,
		`kubepulse_probe_failures_total{node="worker-1",probe="dns",source="canary",reason="dns"} 2`,
		`kubepulse_probe_failures_total{node="worker-1",probe="dns",source="canary",reason="refused"} 0`,
		`kubepulse_probe_failures_total{node="worker-1",probe="cross_node_pod",source="canary",reason="http_status"} 4`,
	} {
		if !strings.Contains(text.String(), want+"\n") {
			t.Errorf("exposition lacks %q:\n%s", want, text.String())
		}
	}
}

func TestTrackerLabelsHaveNoPeerAddress(t *testing.T) {
	tr, _, _ := newTestTracker()
	failingRound(tr, ProbeCrossNodePod, 20, errors.New("dial tcp 10.1.0.7:8080: i/o timeout"))
	ip := regexp.MustCompile(`\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}`)
	series := 0
	for _, f := range tr.Families("worker-1") {
		for _, s := range f.Samples {
			series++
			for _, l := range s.Labels {
				if ip.MatchString(l.Value) || strings.Contains(l.Value, ":8080") {
					t.Errorf("%s label %s=%q carries a peer address", f.Name, l.Name, l.Value)
				}
				if l.Name == "reason" && !contains(Reasons, l.Value) {
					t.Errorf("reason %q is not in the fixed set", l.Value)
				}
			}
		}
	}
	// 20 failing peers must not add series: 1 attempts series and 5 reasons.
	if series != 6 {
		t.Errorf("series = %d, want 6 (cardinality must not grow with peers)", series)
	}
}

func contains(s []string, v string) bool {
	for _, x := range s {
		if x == v {
			return true
		}
	}
	return false
}

func TestTrackerLogRateLimit(t *testing.T) {
	tr, clk, buf := newTestTracker()
	timeout := context.DeadlineExceeded

	// A burst of ten rounds within one minute: one line, nine rounds suppressed.
	for range 10 {
		failingRound(tr, ProbeDNS, 2, timeout)
		clk.Step(time.Second)
	}
	lines := buf.lines()
	if len(lines) != 1 {
		t.Fatalf("burst wrote %d lines, want 1:\n%s", len(lines), strings.Join(lines, "\n"))
	}
	for _, want := range []string{`"probe":"dns"`, `"reason":"timeout"`, `"suppressed":0`, `"failed":2`, `"timeout_ms":2000`, `"round_ms":`, `"source":"canary"`} {
		if !strings.Contains(lines[0], want) {
			t.Errorf("first line lacks %s: %s", want, lines[0])
		}
	}

	// Another reason and another probe are limited separately.
	failingRound(tr, ProbeDNS, 1, &HTTPStatusError{Code: 500})
	failingRound(tr, ProbeCrossNodePod, 1, timeout)
	if n := len(buf.lines()); n != 3 {
		t.Fatalf("after a new reason and a new probe: %d lines, want 3", n)
	}

	// After 60 s the next failure logs, with the 9 suppressed rounds (18 failures) counted.
	clk.Step(61 * time.Second)
	failingRound(tr, ProbeDNS, 2, timeout)
	lines = buf.lines()
	if len(lines) != 4 {
		t.Fatalf("after the interval: %d lines, want 4", len(lines))
	}
	if !strings.Contains(lines[3], `"suppressed":18`) {
		t.Errorf("line after the interval lacks suppressed=18: %s", lines[3])
	}
}

func TestTrackerNoLogWithoutFailures(t *testing.T) {
	tr, _, buf := newTestTracker()
	rec := tr.Begin(ProbeDNS, time.Second)
	fn := rec.Wrap(func(context.Context, string) (time.Duration, error) { return time.Millisecond, nil })
	r := Fanout(context.Background(), []string{"a", "b"}, 0, 2, time.Now().Add(time.Hour), time.Now, fn, nil)
	rec.End(r)
	if len(buf.lines()) != 0 {
		t.Errorf("a clean round logged: %v", buf.lines())
	}
	if att, _ := tr.Counts(ProbeDNS); att != 2 {
		t.Errorf("attempts = %d, want 2", att)
	}
}

func TestTrackerMasksCredentialsInLoggedError(t *testing.T) {
	tr, _, buf := newTestTracker()
	failingRound(tr, ProbeCrossNodePod, 1, errors.New(`Get "http://user:hunter2@10.1.0.1:8080/ok": token=abcdef0123456789abcdef`))
	line := strings.Join(buf.lines(), "\n")
	if strings.Contains(line, "hunter2") || strings.Contains(line, "abcdef0123456789abcdef") {
		t.Errorf("credential in the log line: %s", line)
	}
	if !strings.Contains(line, "10.1.0.1:8080") {
		t.Errorf("peer identity missing from the log line: %s", line)
	}
}

// TestAgentProberExportsFailureCounters runs the agent's probe round against a failing peer and a
// local canary that reports its own counters.
func TestAgentProberExportsFailureCounters(t *testing.T) {
	broken := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		http.Error(w, "no", http.StatusServiceUnavailable)
	}))
	t.Cleanup(broken.Close)
	canary := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte(`kubepulse_probe_attempts_total{node="n",probe="dns",source="canary"} 7
kubepulse_probe_failures_total{node="n",probe="dns",source="canary",reason="timeout"} 2
kubepulse_probe_failures_total{node="n",probe="dns",source="canary",reason="bogus"} 9
kubepulse_probe_failures_total{node="n",probe="cross_node_host",source="canary",reason="timeout"} 9
`))
	}))
	t.Cleanup(canary.Close)
	p := New(Config{
		NodeName: "worker-1", CrossNode: true, Interval: time.Second, Timeout: time.Second,
		Targets: func() Targets {
			return Targets{Local: strings.TrimPrefix(canary.URL, "http://"), Remote: []string{strings.TrimPrefix(broken.URL, "http://")}}
		},
		Logger: slog.New(slog.NewJSONHandler(&syncBuffer{}, nil)),
	})
	p.round(context.Background())
	var text strings.Builder
	if err := metrics.WriteText(&text, p.Families()); err != nil {
		t.Fatal(err)
	}
	for _, want := range []string{
		`kubepulse_probe_attempts_total{node="worker-1",probe="cross_node_host",source="agent"} 1`,
		`kubepulse_probe_failures_total{node="worker-1",probe="cross_node_host",source="agent",reason="http_status"} 1`,
		`kubepulse_probe_attempts_total{node="worker-1",probe="dns",source="canary"} 7`,
		`kubepulse_probe_failures_total{node="worker-1",probe="dns",source="canary",reason="timeout"} 2`,
	} {
		if !strings.Contains(text.String(), want+"\n") {
			t.Errorf("exposition lacks %q:\n%s", want, text.String())
		}
	}
	if strings.Contains(text.String(), "bogus") || strings.Contains(text.String(), `source="canary",reason="timeout"} 9`) {
		t.Errorf("unknown reason or a canary-sourced cross_node_host series was re-exported:\n%s", text.String())
	}
}
