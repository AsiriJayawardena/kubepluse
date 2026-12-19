package canary

import (
	"context"
	"log/slog"
	"maps"
	"math/rand/v2"
	"net"
	"net/http"
	"net/netip"
	"slices"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	"k8s.io/utils/clock"

	"kubepulse.example.io/agent/internal/metrics"
	"kubepulse.example.io/agent/internal/probes"
)

// Resolver resolves host names; *net.Resolver implements it.
type Resolver interface {
	LookupHost(ctx context.Context, host string) ([]string, error)
}

// ProberConfig configures a Prober.
type ProberConfig struct {
	// NodeName labels the probe metrics; the local agent re-exports them with its own.
	NodeName string
	// Targets returns the peers as "host:port", and false before the first accepted PUT /peers.
	Targets func() ([]string, bool)
	// CrossNode, DNS and LargePayload turn the three probes on.
	CrossNode, DNS, LargePayload bool
	// DNSNames are resolved every round.
	DNSNames []string
	// LargePayloadBytes is the expected size of a peer's GET /large.
	LargePayloadBytes int
	// Interval is the round interval; Timeout bounds one probe.
	Interval, Timeout time.Duration
	// Concurrency defaults to probes.DefaultConcurrency.
	Concurrency int
	// Client defaults to probes.NewClient(); Resolver to net.DefaultResolver.
	Client   *http.Client
	Resolver Resolver
	// Intn picks the large-payload peer; defaults to math/rand/v2.
	Intn func(n int) int
	// Clock defaults to the real clock; Logger to slog.Default().
	Clock  clock.WithTicker
	Logger *slog.Logger
}

// Prober probes the canary's peers every interval (agent-protocol.md, "Canary"): GET /ok on every
// peer (cross_node_pod), a lookup of every DNS name (dns), and GET /large from one random peer
// (large_payload). Before the first accepted PUT /peers it has no peers and runs only the DNS
// probe.
type Prober struct {
	cfg     ProberConfig
	latency map[string]*metrics.Histogram
	tracker *probes.Tracker
	ratios  atomic.Pointer[map[string]float64]

	// Only Run's goroutine touches this.
	offset int
}

// NewProber returns a Prober. It panics when Targets is nil or an interval is not positive.
func NewProber(cfg ProberConfig) *Prober {
	if cfg.Targets == nil || cfg.Interval <= 0 || cfg.Timeout <= 0 {
		panic("canary: Targets, Interval and Timeout are required")
	}
	if cfg.Concurrency <= 0 {
		cfg.Concurrency = probes.DefaultConcurrency
	}
	if cfg.Client == nil {
		cfg.Client = probes.NewClient()
	}
	if cfg.Resolver == nil {
		cfg.Resolver = net.DefaultResolver
	}
	if cfg.Intn == nil {
		cfg.Intn = rand.IntN // peer choice only; no security property depends on it
	}
	if cfg.Clock == nil {
		cfg.Clock = clock.RealClock{}
	}
	if cfg.Logger == nil {
		cfg.Logger = slog.Default()
	}
	p := &Prober{cfg: cfg, latency: map[string]*metrics.Histogram{},
		tracker: probes.NewTracker("canary", cfg.Logger, cfg.Clock)}
	for _, probe := range probes.CanaryProbes {
		p.latency[probe] = metrics.NewHistogram(metrics.ProbeLatencyBuckets)
		if p.enabled(probe) {
			p.tracker.Register(probe)
		}
	}
	p.ratios.Store(&map[string]float64{})
	return p
}

// PeerTargets adapts Server.Peers to ProberConfig.Targets: each peer at port.
func PeerTargets(s *Server, port int) func() ([]string, bool) {
	return func() ([]string, bool) {
		peers, ok := s.Peers()
		if !ok {
			return nil, false
		}
		out := make([]string, len(peers))
		for i, ip := range peers {
			out[i] = netip.AddrPortFrom(ip, uint16(port)).String() //nolint:gosec // G115: port is validated to 1-65535 by config
		}
		return out, true
	}
}

// Run probes every Interval until ctx is done.
func (p *Prober) Run(ctx context.Context) {
	for {
		start := p.cfg.Clock.Now()
		p.round(ctx)
		if ctx.Err() != nil {
			return
		}
		wait := p.cfg.Interval - p.cfg.Clock.Since(start)
		if wait <= 0 {
			continue
		}
		t := p.cfg.Clock.NewTimer(wait)
		select {
		case <-ctx.Done():
			t.Stop()
			return
		case <-t.C():
		}
	}
}

// round runs the enabled probes concurrently and publishes their ratios. A probe without data
// (no peers yet, or disabled) has no ratio.
func (p *Prober) round(ctx context.Context) {
	peers, _ := p.cfg.Targets()
	start := p.cfg.Clock.Now()
	var (
		mu     sync.Mutex
		ratios = map[string]float64{}
		wg     sync.WaitGroup
	)
	set := func(probe string, r probes.Round) {
		if v, ok := r.Ratio(); ok {
			mu.Lock()
			ratios[probe] = v
			mu.Unlock()
		}
	}
	observe := func(probe string) func(time.Duration) {
		h := p.latency[probe]
		return func(d time.Duration) { h.Observe(d.Seconds()) }
	}
	if p.cfg.CrossNode && len(peers) > 0 {
		wg.Add(1)
		offset := p.offset
		p.offset += len(peers)
		go func() {
			defer wg.Done()
			rec := p.tracker.Begin(probes.ProbeCrossNodePod, p.cfg.Timeout)
			r := probes.Fanout(ctx, peers, offset, p.cfg.Concurrency,
				probes.RoundDeadline(start, p.cfg.Interval, p.cfg.Timeout), p.cfg.Clock.Now,
				rec.Wrap(func(ctx context.Context, addr string) (time.Duration, error) {
					return probes.Get(ctx, p.cfg.Client, "http://"+addr+"/ok", p.cfg.Timeout, -1)
				}), observe(probes.ProbeCrossNodePod))
			p.endRound(ctx, rec, r)
			set(probes.ProbeCrossNodePod, r)
		}()
	}
	if p.cfg.DNS && len(p.cfg.DNSNames) > 0 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			// At most 32 names (config), each bounded by the timeout: all run at once.
			rec := p.tracker.Begin(probes.ProbeDNS, p.cfg.Timeout)
			r := probes.Fanout(ctx, p.cfg.DNSNames, 0, len(p.cfg.DNSNames), start.Add(p.cfg.Interval), p.cfg.Clock.Now,
				rec.Wrap(p.lookup), observe(probes.ProbeDNS))
			p.endRound(ctx, rec, r)
			set(probes.ProbeDNS, r)
		}()
	}
	if p.cfg.LargePayload && len(peers) > 0 {
		wg.Add(1)
		peer := peers[p.cfg.Intn(len(peers))]
		go func() {
			defer wg.Done()
			rec := p.tracker.Begin(probes.ProbeLargePayload, p.cfg.Timeout)
			r := probes.Fanout(ctx, []string{peer}, 0, 1, start.Add(p.cfg.Interval), p.cfg.Clock.Now,
				rec.Wrap(func(ctx context.Context, addr string) (time.Duration, error) {
					return probes.Get(ctx, p.cfg.Client, "http://"+addr+"/large", p.cfg.Timeout, int64(p.cfg.LargePayloadBytes))
				}), observe(probes.ProbeLargePayload))
			p.endRound(ctx, rec, r)
			set(probes.ProbeLargePayload, r)
		}()
	}
	wg.Wait()
	if ctx.Err() == nil {
		p.ratios.Store(&ratios)
	}
}

// endRound logs the round's failures unless the process is shutting down (a cancelled round is not
// a probe failure).
func (p *Prober) endRound(ctx context.Context, rec *probes.RoundRec, r probes.Round) {
	if ctx.Err() == nil {
		rec.End(r)
	}
}

func (p *Prober) lookup(ctx context.Context, name string) (time.Duration, error) {
	ctx, cancel := context.WithTimeout(ctx, p.cfg.Timeout)
	defer cancel()
	start := time.Now()
	addrs, err := p.cfg.Resolver.LookupHost(ctx, name)
	if err != nil {
		return 0, err
	}
	if len(addrs) == 0 {
		return 0, probes.ErrNoAddresses
	}
	return time.Since(start), nil
}

// Families returns kubepulse_probe_success_ratio (source="canary") and
// kubepulse_probe_latency_seconds for the enabled probes.
func (p *Prober) Families() []metrics.Family {
	ratios := *p.ratios.Load()
	ratio := metrics.ProbeSuccessRatio.Family()
	for _, probe := range slices.Sorted(maps.Keys(ratios)) {
		ratio.Samples = append(ratio.Samples, metrics.ProbeSuccessRatio.Sample(ratios[probe], p.cfg.NodeName, probe, "canary"))
	}
	latency := metrics.ProbeLatencySeconds.Family()
	for _, probe := range probes.CanaryProbes {
		if !p.enabled(probe) {
			continue
		}
		latency.Samples = append(latency.Samples,
			metrics.ProbeLatencySeconds.HistogramSample(p.latency[probe].Value(), p.cfg.NodeName, probe))
	}
	return append([]metrics.Family{ratio, latency}, p.tracker.Families(p.cfg.NodeName)...)
}

func (p *Prober) enabled(probe string) bool {
	switch probe {
	case probes.ProbeCrossNodePod:
		return p.cfg.CrossNode
	case probes.ProbeDNS:
		return p.cfg.DNS
	case probes.ProbeLargePayload:
		return p.cfg.LargePayload
	}
	return false
}

// String describes the enabled probes for the start-up log.
func (p *Prober) String() string {
	return "crossNode=" + strconv.FormatBool(p.cfg.CrossNode) + " dns=" + strconv.FormatBool(p.cfg.DNS) +
		" largePayload=" + strconv.FormatBool(p.cfg.LargePayload)
}
