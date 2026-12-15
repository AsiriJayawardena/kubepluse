package probes

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// canaryHandler serves /ok and /large like the canary, and fails or stalls on request.
func canaryHandler(status int, stall time.Duration, largeBytes int) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if stall > 0 {
			select {
			case <-r.Context().Done():
				return
			case <-time.After(stall):
			}
		}
		if status != http.StatusOK {
			http.Error(w, "nope", status)
			return
		}
		switch r.URL.Path {
		case "/ok":
			_, _ = io.WriteString(w, "ok")
		case "/large":
			_, _ = io.WriteString(w, strings.Repeat("a", largeBytes))
		default:
			http.NotFound(w, r)
		}
	})
}

func newCanary(t *testing.T, h http.Handler) string {
	t.Helper()
	srv := httptest.NewServer(h)
	t.Cleanup(srv.Close)
	return strings.TrimPrefix(srv.URL, "http://")
}

func TestGet(t *testing.T) {
	ok := newCanary(t, canaryHandler(http.StatusOK, 0, 100))
	failing := newCanary(t, canaryHandler(http.StatusInternalServerError, 0, 0))
	slow := newCanary(t, canaryHandler(http.StatusOK, 5*time.Second, 0))
	big := newCanary(t, http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, strings.Repeat("x", 1000))
	}))
	redirect := newCanary(t, http.RedirectHandler("http://"+ok+"/ok", http.StatusFound))
	client := NewClient()
	ctx := context.Background()

	tests := []struct {
		name    string
		url     string
		want    int64
		wantErr string
	}{
		{name: "ok", url: "http://" + ok + "/ok", want: -1},
		{name: "large of the expected size", url: "http://" + ok + "/large", want: 100},
		{name: "large of another size", url: "http://" + ok + "/large", want: 99, wantErr: "body of"},
		{name: "server error", url: "http://" + failing + "/ok", want: -1, wantErr: "status 500"},
		{name: "ok body too large", url: "http://" + big + "/ok", want: -1, wantErr: "body of"},
		{name: "redirect is not followed", url: "http://" + redirect + "/ok", want: -1, wantErr: "status 302"},
		{name: "timeout", url: "http://" + slow + "/ok", want: -1, wantErr: "deadline exceeded"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			start := time.Now()
			d, err := Get(ctx, client, tc.url, 300*time.Millisecond, tc.want)
			if tc.wantErr == "" {
				if err != nil || d <= 0 {
					t.Fatalf("Get = %v, %v; want a positive latency", d, err)
				}
				return
			}
			if err == nil || !strings.Contains(err.Error(), tc.wantErr) {
				t.Fatalf("Get error %v, want %q", err, tc.wantErr)
			}
			if elapsed := time.Since(start); elapsed > 3*time.Second {
				t.Fatalf("Get took %v despite the 300ms timeout", elapsed)
			}
		})
	}
}

func TestFanoutBoundsConcurrencyAndCounts(t *testing.T) {
	targets := make([]string, 100)
	for i := range targets {
		targets[i] = fmt.Sprintf("t%d", i)
	}
	var inFlight, peak atomic.Int32
	var observed atomic.Int32
	probe := func(_ context.Context, target string) (time.Duration, error) {
		n := inFlight.Add(1)
		for {
			p := peak.Load()
			if n <= p || peak.CompareAndSwap(p, n) {
				break
			}
		}
		time.Sleep(time.Millisecond)
		inFlight.Add(-1)
		if strings.HasSuffix(target, "7") {
			return 0, fmt.Errorf("unreachable")
		}
		return time.Millisecond, nil
	}
	r := Fanout(context.Background(), targets, 0, 8, time.Now().Add(time.Hour), time.Now, probe,
		func(time.Duration) { observed.Add(1) })
	if r.Attempted != 100 || r.OK != 90 || r.Skipped != 0 {
		t.Fatalf("round = %+v, want 100 attempted, 90 ok", r)
	}
	if got, _ := r.Ratio(); got != 0.9 {
		t.Errorf("ratio = %v, want 0.9", got)
	}
	if observed.Load() != 90 {
		t.Errorf("observed %d latencies, want one per success (90)", observed.Load())
	}
	if p := peak.Load(); p > 8 || p < 2 {
		t.Errorf("peak concurrency %d, want 2..8", p)
	}
	if _, ok := (Round{}).Ratio(); ok {
		t.Error("an empty round has a ratio; want no data")
	}
}

func TestFanoutDeadlineSkipsAndOffsetRotates(t *testing.T) {
	targets := []string{"a", "b", "c", "d", "e"}
	base := time.Date(2026, 12, 15, 10, 0, 0, 0, time.UTC)
	var mu sync.Mutex
	var order []string
	takes := 0
	now := func() time.Time {
		// The clock passes the deadline after two probes have started.
		mu.Lock()
		defer mu.Unlock()
		takes++
		if takes > 2 {
			return base.Add(time.Minute)
		}
		return base
	}
	probe := func(_ context.Context, target string) (time.Duration, error) {
		mu.Lock()
		order = append(order, target)
		mu.Unlock()
		return time.Millisecond, nil
	}
	r := Fanout(context.Background(), targets, 3, 1, base.Add(time.Second), now, probe, nil)
	if r.Attempted != 2 || r.OK != 2 || r.Skipped != 3 {
		t.Fatalf("round = %+v, want 2 attempted and 3 skipped", r)
	}
	if strings.Join(order, ",") != "d,e" {
		t.Errorf("probed %v, want the round to start at offset 3 (d, e)", order)
	}

	// A cancelled context starts nothing.
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	r = Fanout(ctx, targets, -7, 4, base.Add(time.Hour), func() time.Time { return base }, probe, nil)
	if r.Attempted != 0 || r.Skipped != 5 {
		t.Errorf("cancelled round = %+v, want everything skipped", r)
	}
	if r := Fanout(context.Background(), nil, 0, 4, base, time.Now, probe, nil); r != (Round{}) {
		t.Errorf("round without targets = %+v", r)
	}
}

func TestRoundDeadline(t *testing.T) {
	start := time.Date(2026, 12, 15, 10, 0, 0, 0, time.UTC)
	if got := RoundDeadline(start, 15*time.Second, 2*time.Second); !got.Equal(start.Add(13 * time.Second)) {
		t.Errorf("deadline = %v, want 13s in", got.Sub(start))
	}
	if got := RoundDeadline(start, time.Second, time.Second); !got.Equal(start.Add(500 * time.Millisecond)) {
		t.Errorf("deadline with timeout = interval = %v, want half the interval", got.Sub(start))
	}
}
