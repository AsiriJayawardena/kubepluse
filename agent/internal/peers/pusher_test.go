package peers

import (
	"bytes"
	"context"
	"fmt"
	"io"
	"io/fs"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"os"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"testing"
	"time"

	testingclock "k8s.io/utils/clock/testing"

	"kubepulse.example.io/agent/internal/canary"
	"kubepulse.example.io/agent/internal/metrics"
)

const (
	tokenPath = "/etc/kubepulse/peers/token"
	token     = "agent-test-token-0123456789abcdef"
)

// startCanary serves h on 127.0.0.1 and returns its port.
func startCanary(t *testing.T, h http.Handler) int {
	t.Helper()
	srv := httptest.NewServer(h)
	t.Cleanup(srv.Close)
	_, port, err := net.SplitHostPort(strings.TrimPrefix(srv.URL, "http://"))
	if err != nil {
		t.Fatalf("split %s: %v", srv.URL, err)
	}
	n, err := strconv.Atoi(port)
	if err != nil {
		t.Fatalf("port: %v", err)
	}
	return n
}

func realCanary(t *testing.T, mutate func(*canary.Options)) (*canary.Server, int) {
	t.Helper()
	opts := canary.Options{LargePayloadBytes: 16, HostIP: netip.MustParseAddr("127.0.0.1"), Logger: discard()}
	if mutate != nil {
		mutate(&opts)
	}
	s, err := canary.New(opts)
	if err != nil {
		t.Fatalf("canary.New: %v", err)
	}
	return s, startCanary(t, s.Handler())
}

var syncedSnap = Snapshot{
	Synced: true, Local: netip.MustParseAddr("127.0.0.1"),
	Remote: addrs("10.244.2.7", "10.244.3.9", "fd00::4"), RemoteTotal: 3,
}

func files(m map[string]string) func(string) ([]byte, error) {
	return func(p string) ([]byte, error) {
		v, ok := m[p]
		if !ok {
			return nil, fmt.Errorf("open %s: %w", p, fs.ErrNotExist)
		}
		return []byte(v), nil
	}
}

func newPusher(port int, snap Snapshot, mutate func(*PusherConfig)) *Pusher {
	cfg := PusherConfig{
		Snapshot: func() Snapshot { return snap }, Port: port, NodeName: "worker-1", Logger: discard(),
	}
	if mutate != nil {
		mutate(&cfg)
	}
	return NewPusher(cfg)
}

func counter(t *testing.T, p *Pusher, result string) string {
	t.Helper()
	var buf bytes.Buffer
	if err := metrics.WriteText(&buf, []metrics.Family{p.Family()}); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	prefix := `kubepulse_agent_peer_updates_total{node="worker-1",result="` + result + `"} `
	for _, line := range strings.Split(buf.String(), "\n") {
		if strings.HasPrefix(line, prefix) {
			return strings.TrimPrefix(line, prefix)
		}
	}
	t.Fatalf("no %s series in\n%s", result, buf.String())
	return ""
}

func TestPushToRealCanary(t *testing.T) {
	ctx := context.Background()

	t.Run("host-IP mode", func(t *testing.T) {
		s, port := realCanary(t, nil)
		p := newPusher(port, syncedSnap, nil)
		if !p.push(ctx) {
			t.Fatal("no request sent")
		}
		got, ok := s.Peers()
		if !ok || len(got) != 3 || got[2] != netip.MustParseAddr("fd00::4") {
			t.Fatalf("canary peers = %v, %v", got, ok)
		}
		if c := counter(t, p, "accepted"); c != "1" {
			t.Errorf("accepted = %s, want 1", c)
		}
		for _, r := range resultNames[1:] {
			if c := counter(t, p, r); c != "0" {
				t.Errorf("%s = %s, want 0 (every result is present from the start)", r, c)
			}
		}
	})

	t.Run("token mode with the right token", func(t *testing.T) {
		s, port := realCanary(t, func(o *canary.Options) { o.HostIP, o.PeersToken = netip.Addr{}, token })
		p := newPusher(port, syncedSnap, func(c *PusherConfig) {
			c.TokenFile, c.ReadFile = tokenPath, files(map[string]string{tokenPath: token + "\n"})
		})
		p.push(ctx)
		if _, ok := s.Peers(); !ok || counter(t, p, "accepted") != "1" {
			t.Fatal("the canary did not accept the token")
		}
	})

	t.Run("token rotated on disk is picked up", func(t *testing.T) {
		const rotated = "rotated-token-fedcba9876543210"
		_, port := realCanary(t, func(o *canary.Options) { o.HostIP, o.PeersToken = netip.Addr{}, rotated })
		var mu sync.Mutex
		current := token
		p := newPusher(port, syncedSnap, func(c *PusherConfig) {
			c.TokenFile = tokenPath
			c.ReadFile = func(string) ([]byte, error) { mu.Lock(); defer mu.Unlock(); return []byte(current), nil }
		})
		p.push(ctx)
		mu.Lock()
		current = rotated
		mu.Unlock()
		p.push(ctx)
		if counter(t, p, "unauthorized") != "1" || counter(t, p, "accepted") != "1" {
			t.Fatalf("unauthorized %s accepted %s, want 1 and 1", counter(t, p, "unauthorized"), counter(t, p, "accepted"))
		}
	})

	t.Run("token mode without a token", func(t *testing.T) {
		_, port := realCanary(t, func(o *canary.Options) { o.HostIP, o.PeersToken = netip.Addr{}, token })
		p := newPusher(port, syncedSnap, nil)
		p.push(ctx)
		if counter(t, p, "unauthorized") != "1" {
			t.Fatal("want unauthorized")
		}
	})

	t.Run("source address rewritten", func(t *testing.T) {
		_, port := realCanary(t, func(o *canary.Options) { o.HostIP = netip.MustParseAddr("10.0.0.5") })
		p := newPusher(port, syncedSnap, nil)
		p.push(ctx)
		if counter(t, p, "forbidden") != "1" {
			t.Fatal("want forbidden")
		}
	})

	t.Run("token file unreadable or invalid: nothing is sent", func(t *testing.T) {
		var hits atomic.Int32
		port := startCanary(t, http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			hits.Add(1)
			w.WriteHeader(http.StatusNoContent)
		}))
		for _, content := range []map[string]string{{}, {tokenPath: "short"}} {
			p := newPusher(port, syncedSnap, func(c *PusherConfig) { c.TokenFile, c.ReadFile = tokenPath, files(content) })
			p.push(ctx)
			if counter(t, p, "error") != "1" {
				t.Errorf("token file %v: want result error", content)
			}
		}
		if n := hits.Load(); n != 0 {
			t.Errorf("%d requests sent without a valid token", n)
		}
	})
}

func TestPushResultCodes(t *testing.T) {
	codes := map[int]string{
		http.StatusBadRequest:            "invalid",
		http.StatusRequestEntityTooLarge: "too_large",
		http.StatusUnsupportedMediaType:  "unsupported_media_type",
		http.StatusInternalServerError:   "error",
		http.StatusOK:                    "accepted",
	}
	for code, want := range codes {
		var mu sync.Mutex
		var gotCT, gotAuth string
		var gotBody []byte
		port := startCanary(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			mu.Lock()
			gotCT, gotAuth = r.Header.Get("Content-Type"), r.Header.Get("Authorization")
			gotBody, _ = io.ReadAll(r.Body)
			mu.Unlock()
			w.WriteHeader(code)
		}))
		p := newPusher(port, syncedSnap, nil)
		p.push(context.Background())
		if c := counter(t, p, want); c != "1" {
			t.Errorf("status %d: %s = %s, want 1", code, want, c)
		}
		mu.Lock()
		ct, auth, body := gotCT, gotAuth, string(gotBody)
		mu.Unlock()
		if ct != "application/json" || auth != "" {
			t.Errorf("headers: Content-Type %q, Authorization %q", ct, auth)
		}
		if body != `{"peers":["10.244.2.7","10.244.3.9","fd00::4"]}` {
			t.Errorf("body %s", body)
		}
	}

	// Nothing listens on the port: unreachable.
	ln, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	tcp, ok := ln.Addr().(*net.TCPAddr)
	if !ok {
		t.Fatalf("listener address %T", ln.Addr())
	}
	port := tcp.Port
	_ = ln.Close()
	p := newPusher(port, syncedSnap, nil)
	p.push(context.Background())
	if counter(t, p, "unreachable") != "1" {
		t.Error("want unreachable")
	}
}

func TestPushWaitsForSyncAndLocalCanary(t *testing.T) {
	var hits atomic.Int32
	port := startCanary(t, http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		hits.Add(1)
		w.WriteHeader(http.StatusNoContent)
	}))
	if newPusher(port, Snapshot{}, nil).push(context.Background()) {
		t.Error("pushed before the informer synced")
	}
	if newPusher(port, Snapshot{Synced: true, Remote: addrs("10.244.2.7")}, nil).push(context.Background()) {
		t.Error("pushed without a local canary")
	}
	// An empty list is still sent: the canary then probes nothing.
	if !newPusher(port, Snapshot{Synced: true, Local: netip.MustParseAddr("127.0.0.1")}, nil).push(context.Background()) || hits.Load() != 1 {
		t.Errorf("an empty peer list was not sent (hits %d)", hits.Load())
	}
}

func TestPusherRunSchedule(t *testing.T) {
	var mu sync.Mutex
	var hits int
	port := startCanary(t, http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		mu.Lock()
		hits++
		mu.Unlock()
		w.WriteHeader(http.StatusNoContent)
	}))
	count := func() int { mu.Lock(); defer mu.Unlock(); return hits }
	fc := testingclock.NewFakeClock(time.Date(2026, 12, 15, 10, 0, 0, 0, time.UTC))
	p := newPusher(port, syncedSnap, func(c *PusherConfig) { c.Clock = fc })
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { p.Run(ctx); close(done) }()

	waitFor(t, "first push at start", func() bool { return count() == 1 && fc.HasWaiters() })
	fc.Step(29 * time.Second)
	time.Sleep(20 * time.Millisecond)
	if count() != 1 {
		t.Fatal("pushed before 30 s")
	}
	fc.Step(time.Second)
	waitFor(t, "push every 30 s", func() bool { return count() == 2 && fc.HasWaiters() })

	// A change pushes at once, but not sooner than 1 s after the previous push.
	p.Trigger()
	p.Trigger() // coalesced
	waitFor(t, "min-gap wait", fc.HasWaiters)
	time.Sleep(20 * time.Millisecond)
	if count() != 2 {
		t.Fatal("pushed within the minimum gap")
	}
	fc.Step(time.Second)
	waitFor(t, "push on change", func() bool { return count() == 3 && fc.HasWaiters() })

	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not stop")
	}
}

func TestPushSourceAddress(t *testing.T) {
	for _, src := range []string{"127.0.0.1", "127.0.0.2"} {
		t.Run(src, func(t *testing.T) {
			var got atomic.Value
			port := startCanary(t, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				host, _, _ := net.SplitHostPort(r.RemoteAddr)
				got.Store(host)
				w.WriteHeader(http.StatusNoContent)
			}))
			p := newPusher(port, syncedSnap, func(c *PusherConfig) { c.SourceAddr = netip.MustParseAddr(src) })
			p.push(context.Background())
			if p.SourceFallbacks() != 0 {
				t.Skipf("cannot bind %s on this host", src)
			}
			if host, _ := got.Load().(string); host != src {
				t.Errorf("the canary saw source %q, want %s", host, src)
			}
			if counter(t, p, "accepted") != "1" {
				t.Error("push not accepted")
			}
		})
	}
}

func TestPushSourceBindFailureFallsBack(t *testing.T) {
	var hits atomic.Int32
	port := startCanary(t, http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		hits.Add(1)
		w.WriteHeader(http.StatusNoContent)
	}))
	// 192.0.2.1 (TEST-NET-1) is on no local interface, so binding it fails.
	var logs bytes.Buffer
	lg := slog.New(slog.NewTextHandler(&logs, nil))
	p := newPusher(port, syncedSnap, func(c *PusherConfig) {
		c.SourceAddr = netip.MustParseAddr("192.0.2.1")
		c.Logger = lg
	})
	for range 3 {
		p.push(context.Background())
	}
	if hits.Load() != 3 || counter(t, p, "accepted") != "3" {
		t.Errorf("pushes after a bind failure: %d hits, accepted %s; want 3", hits.Load(), counter(t, p, "accepted"))
	}
	if p.SourceFallbacks() != 3 {
		t.Errorf("fallbacks = %d, want 3", p.SourceFallbacks())
	}
	if n := strings.Count(logs.String(), "cannot use the node IP"); n != 1 {
		t.Errorf("logged the fallback %d times, want once:\n%s", n, logs.String())
	}
	var buf bytes.Buffer
	if err := metrics.WriteText(&buf, []metrics.Family{p.FallbackFamily()}); err != nil {
		t.Fatal(err)
	}
	if want := `kubepulse_agent_peer_source_fallback_total{node="worker-1"} 3`; !strings.Contains(buf.String(), want) {
		t.Errorf("exposition lacks %q:\n%s", want, buf.String())
	}
}

func TestSourceDialerOnlyBindErrorsFallBack(t *testing.T) {
	plainCalls := 0
	plain := func(context.Context, string, string) (net.Conn, error) { plainCalls++; return nil, io.EOF }
	mk := func(err error) *sourceDialer {
		return &sourceDialer{
			bound:  func(context.Context, string, string) (net.Conn, error) { return nil, err },
			plain:  plain,
			logger: discard(),
		}
	}
	bind := &net.OpError{Op: "dial", Err: os.NewSyscallError("bind", syscall.EADDRNOTAVAIL)}
	d := mk(bind)
	_, _ = d.DialContext(context.Background(), "tcp", "x:1")
	if plainCalls != 1 || d.fallbacks.Load() != 1 {
		t.Errorf("bind error: plain calls %d, fallbacks %d; want 1, 1", plainCalls, d.fallbacks.Load())
	}
	// A refused or timed-out connection from the bound address is a real result, not a fallback.
	refused := &net.OpError{Op: "dial", Err: os.NewSyscallError("connect", syscall.ECONNREFUSED)}
	d = mk(refused)
	_, err := d.DialContext(context.Background(), "tcp", "x:1")
	if err == nil || plainCalls != 1 || d.fallbacks.Load() != 0 {
		t.Errorf("refused: err %v, plain calls %d, fallbacks %d; want an error and no fallback", err, plainCalls, d.fallbacks.Load())
	}
	d = mk(&net.OpError{Op: "dial", Err: wsaeaddrnotavail})
	_, _ = d.DialContext(context.Background(), "tcp", "x:1")
	if d.fallbacks.Load() != 1 {
		t.Error("the Windows address-not-available code is not treated as a bind error")
	}
}

func TestPusherRetriesEvery30SecondsAfterFailure(t *testing.T) {
	var mu sync.Mutex
	var hits int
	status := http.StatusForbidden
	port := startCanary(t, http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		mu.Lock()
		hits++
		s := status
		mu.Unlock()
		w.WriteHeader(s)
	}))
	count := func() int { mu.Lock(); defer mu.Unlock(); return hits }
	var changes atomic.Int32
	fc := testingclock.NewFakeClock(time.Date(2026, 12, 15, 10, 0, 0, 0, time.UTC))
	p := newPusher(port, syncedSnap, func(c *PusherConfig) {
		c.Clock = fc
		c.OnChange = func() { changes.Add(1) }
	})
	if d := p.State(); d.Status != "Unknown" || d.Reason != "Pending" {
		t.Errorf("state before any push = %+v, want Unknown/Pending", d)
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { p.Run(ctx); close(done) }()
	defer func() { cancel(); <-done }()

	waitFor(t, "first failing push", func() bool { return count() == 1 && fc.HasWaiters() })
	if d := p.State(); d.Status != "False" || d.Reason != "Forbidden" {
		t.Errorf("state after 403 = %+v, want False/Forbidden", d)
	}
	// It never gives up: every 30 s, however many failures.
	for i := 2; i <= 5; i++ {
		fc.Step(29 * time.Second)
		time.Sleep(20 * time.Millisecond)
		if count() != i-1 {
			t.Fatalf("pushed before the 30 s retry (attempt %d)", i)
		}
		fc.Step(time.Second)
		n := i
		waitFor(t, "retry after failure", func() bool { return count() == n && fc.HasWaiters() })
	}
	if counter(t, p, "forbidden") != "5" {
		t.Errorf("forbidden = %s, want 5", counter(t, p, "forbidden"))
	}
	if changes.Load() != 1 {
		t.Errorf("OnChange fired %d times for an unchanged failure, want 1", changes.Load())
	}
	mu.Lock()
	status = http.StatusNoContent
	mu.Unlock()
	fc.Step(30 * time.Second)
	waitFor(t, "recovery", func() bool { return count() == 6 && fc.HasWaiters() })
	if d := p.State(); d.Status != "True" || d.Reason != "Delivered" || changes.Load() != 2 {
		t.Errorf("state after recovery = %+v (changes %d), want True/Delivered and 2 changes", d, changes.Load())
	}
}

func TestDeliveryStates(t *testing.T) {
	cases := []struct {
		name   string
		snap   Snapshot
		code   int
		status string
		reason string
	}{
		{"accepted", syncedSnap, 204, "True", "Delivered"},
		{"forbidden", syncedSnap, 403, "False", "Forbidden"},
		{"unauthorized", syncedSnap, 401, "False", "Unauthorized"},
		{"rejected", syncedSnap, 400, "False", "Rejected"},
		{"server error", syncedSnap, 500, "False", "Error"},
		{"no local canary", Snapshot{Synced: true, Remote: addrs("10.244.2.7")}, 204, "False", "NoLocalCanary"},
		{"not synced", Snapshot{}, 204, "Unknown", "Pending"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			port := startCanary(t, http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(tc.code) }))
			p := newPusher(port, tc.snap, nil)
			p.push(context.Background())
			if d := p.State(); d.Status != tc.status || d.Reason != tc.reason || d.Message == "" {
				t.Errorf("state = %+v, want %s/%s with a message", d, tc.status, tc.reason)
			}
		})
	}
	// Nothing listens: unreachable.
	l, err := (&net.ListenConfig{}).Listen(t.Context(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	port := l.Addr().(*net.TCPAddr).Port //nolint:errcheck // a TCP listener
	_ = l.Close()
	p := newPusher(port, syncedSnap, nil)
	p.push(context.Background())
	if d := p.State(); d.Reason != "Unreachable" {
		t.Errorf("state = %+v, want Unreachable", d)
	}
}
