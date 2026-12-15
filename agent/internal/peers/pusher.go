package peers

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/netip"
	"os"
	"sync/atomic"
	"time"

	"k8s.io/utils/clock"

	"kubepulse.example.io/agent/internal/config"
	"kubepulse.example.io/agent/internal/metrics"
)

// Defaults of the pusher (agent-protocol.md, "Canary": every 30 s and on change).
const (
	DefaultPushInterval = 30 * time.Second
	pushTimeout         = 5 * time.Second
	// minPushGap keeps a storm of changes from flooding the canary.
	minPushGap = time.Second
)

// Result is the outcome of one PUT /peers, the "result" label of
// kubepulse_agent_peer_updates_total.
type Result int

// Results.
const (
	ResultAccepted     Result = iota // 204
	ResultUnauthorized               // 401: missing or wrong bearer token
	ResultForbidden                  // 403: source address is not the node's host IP
	ResultInvalid                    // 400: the canary rejected the body (an agent bug)
	ResultTooLarge                   // 413
	ResultUnsupported                // 415
	ResultUnreachable                // no response: the local canary is down or its veth is broken
	ResultError                      // any other status, or the token file is unreadable or invalid
	numResults
)

var resultNames = [numResults]string{
	"accepted", "unauthorized", "forbidden", "invalid", "too_large", "unsupported_media_type", "unreachable", "error",
}

func (r Result) String() string { return resultNames[r] }

// resultHints explain each failure in the logs.
var resultHints = [numResults]string{
	ResultUnauthorized: "the canary requires a different bearer token: mount the same canary.peersTokenSecret into the agent and the canary",
	ResultForbidden:    "the canary saw a source address other than this node's IP (some CNIs rewrite it): set canary.peersTokenSecret",
	ResultInvalid:      "the canary rejected the peer list as invalid",
	ResultTooLarge:     "the peer list exceeds the canary's body limit",
	ResultUnsupported:  "the canary rejected the content type",
	ResultUnreachable:  "the local canary did not answer",
	ResultError:        "PUT /peers failed",
}

// PusherConfig configures a Pusher.
type PusherConfig struct {
	// Snapshot returns the current canary pods (Watcher.Snapshot).
	Snapshot func() Snapshot
	// Port is canary.port.
	Port int
	// NodeName labels the metric.
	NodeName string
	// TokenFile, when set, holds the bearer token (canary.peersTokenSecret). It is read before
	// every request, so a rotated Secret is picked up without a restart.
	TokenFile string
	// ReadFile defaults to os.ReadFile.
	ReadFile func(string) ([]byte, error)
	// Interval defaults to DefaultPushInterval.
	Interval time.Duration
	// Client defaults to a client without proxy and keep-alive.
	Client *http.Client
	// Clock defaults to the real clock; Logger to slog.Default().
	Clock  clock.WithTicker
	Logger *slog.Logger
}

// Pusher sends the remote canary IPs to the local canary.
type Pusher struct {
	cfg     PusherConfig
	trigger chan struct{}
	counts  [numResults]atomic.Uint64

	// Only Run's goroutine touches these.
	last      Result
	lastSent  bool
	noLocal   bool
	lastPush  time.Time
	lastLocal netip.Addr
}

// NewPusher returns a Pusher. It panics when Snapshot is nil or the port is invalid.
func NewPusher(cfg PusherConfig) *Pusher {
	if cfg.Snapshot == nil || cfg.Port < 1 || cfg.Port > 65535 {
		panic("peers: Snapshot and a valid Port are required")
	}
	if cfg.ReadFile == nil {
		cfg.ReadFile = os.ReadFile
	}
	if cfg.Interval <= 0 {
		cfg.Interval = DefaultPushInterval
	}
	if cfg.Client == nil {
		cfg.Client = &http.Client{
			Transport:     &http.Transport{Proxy: nil, DisableKeepAlives: true, MaxResponseHeaderBytes: 4 << 10},
			CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
		}
	}
	if cfg.Clock == nil {
		cfg.Clock = clock.RealClock{}
	}
	if cfg.Logger == nil {
		cfg.Logger = slog.Default()
	}
	return &Pusher{cfg: cfg, trigger: make(chan struct{}, 1)}
}

// Trigger asks for a push now (the watcher saw a change). It never blocks.
func (p *Pusher) Trigger() {
	select {
	case p.trigger <- struct{}{}:
	default:
	}
}

// Run pushes every Interval and on Trigger until ctx is done.
func (p *Pusher) Run(ctx context.Context) {
	for {
		if gap := minPushGap - p.cfg.Clock.Since(p.lastPush); !p.lastPush.IsZero() && gap > 0 {
			if !p.sleep(ctx, gap) {
				return
			}
		}
		p.push(ctx)
		t := p.cfg.Clock.NewTimer(p.cfg.Interval)
		select {
		case <-ctx.Done():
			t.Stop()
			return
		case <-p.trigger:
			t.Stop()
		case <-t.C():
		}
	}
}

func (p *Pusher) sleep(ctx context.Context, d time.Duration) bool {
	t := p.cfg.Clock.NewTimer(d)
	select {
	case <-ctx.Done():
		t.Stop()
		return false
	case <-t.C():
		return true
	}
}

// push sends one PUT /peers when the informer has synced and a local canary exists. It reports
// whether a request was attempted.
func (p *Pusher) push(ctx context.Context) bool {
	snap := p.cfg.Snapshot()
	if !snap.Synced {
		return false
	}
	if !snap.Local.IsValid() {
		if !p.noLocal {
			p.cfg.Logger.Info("no local canary pod yet; PUT /peers waits for it")
		}
		p.noLocal = true
		return false
	}
	p.noLocal = false
	p.lastPush = p.cfg.Clock.Now()
	res := p.send(ctx, snap)
	if ctx.Err() != nil {
		return true
	}
	p.counts[res].Add(1)
	p.logResult(res, snap)
	return true
}

func (p *Pusher) logResult(res Result, snap Snapshot) {
	changed := !p.lastSent || res != p.last || snap.Local != p.lastLocal
	p.last, p.lastSent, p.lastLocal = res, true, snap.Local
	switch {
	case res == ResultAccepted && changed:
		p.cfg.Logger.Info("local canary accepted the peer list", "canary", snap.Local.String(), "peers", len(snap.Remote))
	case res == ResultAccepted:
		p.cfg.Logger.Debug("local canary accepted the peer list", "peers", len(snap.Remote))
	case changed:
		p.cfg.Logger.Warn("PUT /peers failed", "canary", snap.Local.String(), "result", res.String(), "hint", resultHints[res])
	default:
		p.cfg.Logger.Debug("PUT /peers failed", "result", res.String())
	}
}

// peersBody is the PUT /peers body.
type peersBody struct {
	Peers []string `json:"peers"`
}

func (p *Pusher) send(ctx context.Context, snap Snapshot) Result {
	body := peersBody{Peers: make([]string, len(snap.Remote))}
	for i, ip := range snap.Remote {
		body.Peers[i] = ip.String()
	}
	b, err := json.Marshal(body)
	if err != nil {
		return ResultError
	}
	var token config.Secret
	if p.cfg.TokenFile != "" {
		token, err = config.ReadPeersToken(p.cfg.ReadFile, p.cfg.TokenFile)
		if err != nil {
			// The error names the file and the rule, never the token.
			p.cfg.Logger.Warn("peers token unavailable; PUT /peers not sent", "file", p.cfg.TokenFile, "err", err)
			return ResultError
		}
	}
	ctx, cancel := context.WithTimeout(ctx, pushTimeout)
	defer cancel()
	url := "http://" + netip.AddrPortFrom(snap.Local, uint16(p.cfg.Port)).String() + "/peers" //nolint:gosec // G115: Port is checked to be 1-65535 in NewPusher
	req, err := http.NewRequestWithContext(ctx, http.MethodPut, url, bytes.NewReader(b))
	if err != nil {
		return ResultError
	}
	req.Header.Set("Content-Type", "application/json")
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token.Value())
	}
	resp, err := p.cfg.Client.Do(req)
	if err != nil {
		return ResultUnreachable
	}
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4<<10))
	_ = resp.Body.Close()
	switch resp.StatusCode {
	case http.StatusNoContent, http.StatusOK:
		return ResultAccepted
	case http.StatusUnauthorized:
		return ResultUnauthorized
	case http.StatusForbidden:
		return ResultForbidden
	case http.StatusBadRequest:
		return ResultInvalid
	case http.StatusRequestEntityTooLarge:
		return ResultTooLarge
	case http.StatusUnsupportedMediaType:
		return ResultUnsupported
	default:
		return ResultError
	}
}

// Family returns kubepulse_agent_peer_updates_total, with every result present from the start.
func (p *Pusher) Family() metrics.Family {
	d := metrics.AgentPeerUpdatesTotal
	f := d.Family()
	for r := range numResults {
		f.Samples = append(f.Samples, d.Sample(float64(p.counts[r].Load()), p.cfg.NodeName, r.String()))
	}
	return f
}
