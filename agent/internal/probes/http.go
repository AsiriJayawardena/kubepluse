package probes

import (
	"context"
	"fmt"
	"io"
	"net"
	"net/http"
	"sync"
	"time"
)

// DefaultConcurrency bounds the probes in flight at once, in the agent and in the canary. With
// the 2 s default timeout a round of 5,000 unreachable peers cannot finish within the 15 s
// interval; the round deadline (Fanout) then skips the rest, and the rotating start offset
// spreads coverage over rounds. Large-cluster mode (roadmap, Phase 2 "Scale") replaces the full
// mesh with a sampled peer set before the targets reach Fanout.
const DefaultConcurrency = 32

// Body limits of the probe responses: /ok returns 2 bytes.
const (
	maxOKBody      = 64
	maxHeaderBytes = 4 << 10
)

// NewClient returns the HTTP client for probes. Every probe opens a new TCP connection (no
// keep-alive), so each one exercises the route to its peer; no proxy is ever used, and
// redirects are not followed.
func NewClient() *http.Client {
	dialer := &net.Dialer{Timeout: 30 * time.Second, KeepAlive: -1}
	return &http.Client{
		Transport: &http.Transport{
			Proxy:                  nil,
			DialContext:            dialer.DialContext,
			DisableKeepAlives:      true,
			DisableCompression:     true,
			MaxResponseHeaderBytes: maxHeaderBytes,
			ForceAttemptHTTP2:      false,
		},
		CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}
}

// Get fetches url with timeout and reports the time until the whole body was read. It succeeds
// on status 200 with a body of exactly wantBytes, or, when wantBytes is negative, of at most
// maxOKBody bytes.
func Get(ctx context.Context, client *http.Client, url string, timeout time.Duration, wantBytes int64) (time.Duration, error) {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return 0, err
	}
	start := time.Now()
	resp, err := client.Do(req)
	if err != nil {
		return 0, err
	}
	defer func() { _ = resp.Body.Close() }()
	limit := wantBytes
	if limit < 0 {
		limit = maxOKBody
	}
	n, err := io.Copy(io.Discard, io.LimitReader(resp.Body, limit+1))
	elapsed := time.Since(start)
	if err != nil {
		return 0, err
	}
	if resp.StatusCode != http.StatusOK {
		return 0, fmt.Errorf("status %d", resp.StatusCode)
	}
	if n > limit || (wantBytes >= 0 && n != wantBytes) {
		return 0, fmt.Errorf("body of %d bytes, want %d", n, limit)
	}
	return elapsed, nil
}

// Round is the outcome of one round of probes.
type Round struct {
	// Attempted probes were started before the round deadline; OK of them succeeded.
	Attempted, OK int
	// Skipped probes were not started because the round deadline had passed.
	Skipped int
}

// Ratio returns OK/Attempted, and false when nothing was attempted (no data).
func (r Round) Ratio() (float64, bool) {
	if r.Attempted == 0 {
		return 0, false
	}
	return float64(r.OK) / float64(r.Attempted), true
}

// ProbeFunc probes one target and returns the latency of a success, or an error.
type ProbeFunc func(ctx context.Context, target string) (time.Duration, error)

// Fanout probes targets with at most concurrency probes in flight, starting at index offset and
// wrapping around, so successive rounds with a rotating offset cover every target even when the
// deadline cuts rounds short. No probe starts after deadline (by now). observe receives the
// latency of every success; it must be safe for concurrent use.
func Fanout(ctx context.Context, targets []string, offset, concurrency int, deadline time.Time,
	now func() time.Time, probe ProbeFunc, observe func(time.Duration),
) Round {
	n := len(targets)
	if n == 0 {
		return Round{}
	}
	if concurrency < 1 {
		concurrency = 1
	}
	offset = ((offset % n) + n) % n
	var (
		mu    sync.Mutex
		round Round
		next  int
		wg    sync.WaitGroup
	)
	take := func() (string, bool) {
		mu.Lock()
		defer mu.Unlock()
		if next >= n {
			return "", false
		}
		if ctx.Err() != nil || !now().Before(deadline) {
			round.Skipped += n - next
			next = n
			return "", false
		}
		t := targets[(offset+next)%n]
		next++
		round.Attempted++
		return t, true
	}
	for range min(concurrency, n) {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for {
				target, ok := take()
				if !ok {
					return
				}
				d, err := probe(ctx, target)
				if err != nil {
					continue
				}
				if observe != nil {
					observe(d)
				}
				mu.Lock()
				round.OK++
				mu.Unlock()
			}
		}()
	}
	wg.Wait()
	return round
}
