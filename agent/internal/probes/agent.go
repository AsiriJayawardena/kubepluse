// Package probes holds the probe machinery the agent and the canary share, and the agent's probe
// sub-system (docs/specs/agent-protocol.md, "Canary" and "Metrics"):
//
//   - From the host network, GET /ok on every remote canary pod IP each probe interval
//     (probe="cross_node_host", source="agent"). This tests the node's routing table, the path
//     that broke in the Reddit incident.
//   - Scrape the local canary's /metrics over the node-local veth and re-export its
//     cross_node_pod, dns and large_payload results with this node's name and source="canary".
//
// Probes run with bounded concurrency and a round deadline (Fanout), so a round never outlasts
// the interval whatever the number of peers or failures. Each probe opens its own connection.
package probes

import (
	"context"
	"log/slog"
	"maps"
	"net/http"
	"slices"
	"strings"
	"sync/atomic"
	"time"

	"k8s.io/utils/clock"

	"kubepulse.example.io/agent/internal/metrics"
)

// Targets are the canaries to probe: addresses as "host:port".
type Targets struct {
	// Local is the canary on this node, scraped for its results; "" when there is none.
	Local string
	// Remote are the canaries on other nodes, probed from the host network.
	Remote []string
}

// Config configures a Prober.
type Config struct {
	// NodeName labels the exported series.
	NodeName string
	// Targets returns the current targets. It is called once per round.
	Targets func() Targets
	// CrossNode turns the host-network probes on (agent.probes.crossNode.enabled). The local
	// canary is scraped either way.
	CrossNode bool
	// Interval is the round interval; Timeout bounds one probe and the scrape.
	Interval, Timeout time.Duration
	// Concurrency defaults to DefaultConcurrency.
	Concurrency int
	// Client defaults to NewClient().
	Client *http.Client
	// OnRound, when set, is called after every round (the agent asks the reporter to compare).
	OnRound func()
	// Clock defaults to the real clock.
	Clock clock.WithTicker
	// Logger defaults to slog.Default().
	Logger *slog.Logger
}

// Ratios are the NodeReport probe ratios; nil means no data.
type Ratios struct {
	CrossNode, DNS, LargePayload *float64
}

// result is the outcome of the last round.
type result struct {
	host   *float64       // cross_node_host ratio; nil without data or when disabled
	canary *CanaryResults // nil when there is no local canary or the scrape failed
}

// Prober is the agent's probe sub-system.
type Prober struct {
	cfg     Config
	latency *metrics.Histogram // cross_node_host
	tracker *Tracker
	last    atomic.Pointer[result]

	// Only Run's goroutine touches these.
	offset        int
	scrapeFailing bool
	skipping      bool
}

// New returns a Prober. It panics when Targets is nil or an interval is not positive.
func New(cfg Config) *Prober {
	if cfg.Targets == nil || cfg.Interval <= 0 || cfg.Timeout <= 0 {
		panic("probes: Targets, Interval and Timeout are required")
	}
	if cfg.Concurrency <= 0 {
		cfg.Concurrency = DefaultConcurrency
	}
	if cfg.Client == nil {
		cfg.Client = NewClient()
	}
	if cfg.Clock == nil {
		cfg.Clock = clock.RealClock{}
	}
	if cfg.Logger == nil {
		cfg.Logger = slog.Default()
	}
	p := &Prober{cfg: cfg, latency: metrics.NewHistogram(metrics.ProbeLatencyBuckets),
		tracker: NewTracker("agent", cfg.Logger, cfg.Clock)}
	if cfg.CrossNode {
		p.tracker.Register(ProbeCrossNodeHost)
	}
	p.last.Store(&result{})
	return p
}

// Run probes every Interval until ctx is done. A round that overruns starts the next one at once.
func (p *Prober) Run(ctx context.Context) {
	for {
		start := p.cfg.Clock.Now()
		p.round(ctx)
		if ctx.Err() != nil {
			return
		}
		if p.cfg.OnRound != nil {
			p.cfg.OnRound()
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

// RoundDeadline is when a round that started at start stops starting probes: early enough for
// the probes in flight to finish within the interval, and at least half an interval in.
func RoundDeadline(start time.Time, interval, timeout time.Duration) time.Time {
	return start.Add(max(interval-timeout, interval/2))
}

// round scrapes the local canary, probes the remote ones and publishes the result.
func (p *Prober) round(ctx context.Context) {
	targets := p.cfg.Targets()
	start := p.cfg.Clock.Now()
	res := &result{canary: p.scrape(ctx, targets.Local)}
	if p.cfg.CrossNode {
		rec := p.tracker.Begin(ProbeCrossNodeHost, p.cfg.Timeout)
		r := Fanout(ctx, targets.Remote, p.offset, p.cfg.Concurrency,
			RoundDeadline(start, p.cfg.Interval, p.cfg.Timeout), p.cfg.Clock.Now,
			rec.Wrap(func(ctx context.Context, addr string) (time.Duration, error) {
				return Get(ctx, p.cfg.Client, "http://"+addr+"/ok", p.cfg.Timeout, -1)
			}),
			func(d time.Duration) { p.latency.Observe(d.Seconds()) })
		if ctx.Err() == nil {
			rec.End(r)
		}
		p.offset += r.Attempted
		if ratio, ok := r.Ratio(); ok {
			res.host = &ratio
		}
		if skipping := r.Skipped > 0; skipping != p.skipping {
			p.skipping = skipping
			if skipping {
				p.cfg.Logger.Warn("probe round deadline reached; remaining peers are probed in later rounds",
					"attempted", r.Attempted, "skipped", r.Skipped)
			}
		}
	}
	if ctx.Err() == nil {
		p.last.Store(res)
	}
}

// scrape fetches and parses the local canary's /metrics; nil when there is no local canary or the
// scrape fails.
func (p *Prober) scrape(ctx context.Context, addr string) *CanaryResults {
	if addr == "" {
		return nil
	}
	res, err := scrapeCanary(ctx, p.cfg.Client, "http://"+addr+"/metrics", p.cfg.Timeout)
	if err != nil {
		if !p.scrapeFailing && ctx.Err() == nil {
			p.cfg.Logger.Warn("local canary scrape failed; canary probe results are unknown until it recovers",
				"canary", addr, "err", err)
		}
		p.scrapeFailing = true
		return nil
	}
	if p.scrapeFailing {
		p.cfg.Logger.Info("local canary scrape recovered", "canary", addr)
	}
	p.scrapeFailing = false
	return &res
}

func scrapeCanary(ctx context.Context, client *http.Client, url string, timeout time.Duration) (CanaryResults, error) {
	ctx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return CanaryResults{}, err
	}
	req.Header.Set("Accept", metrics.ContentType)
	resp, err := client.Do(req)
	if err != nil {
		return CanaryResults{}, err
	}
	defer func() { _ = resp.Body.Close() }()
	if resp.StatusCode != http.StatusOK {
		return CanaryResults{}, &statusError{code: resp.StatusCode}
	}
	return ParseCanaryMetrics(resp.Body)
}

type statusError struct{ code int }

func (e *statusError) Error() string { return "status " + http.StatusText(e.code) }

// Ratios returns the NodeReport ratios of the last round. crossNode is the lower of the host
// (cross_node_host) and pod-to-pod (cross_node_pod) ratios, so a failure on either path shows, and
// is absent unless the pod-to-pod ratio exists;
// dns and largePayload come from the canary.
func (p *Prober) Ratios() Ratios {
	res := p.last.Load()
	var out Ratios
	var canary map[string]float64
	if res.canary != nil {
		canary = res.canary.Ratios
	}
	// The pod path is the one that broke in the motivating incident and the one that needs the
	// canary mesh, so the host ratio alone never stands in for it: without pod data (no peers
	// delivered, the canary not scraped) crossNode is unknown, not healthy.
	if pod, ok := canary[ProbeCrossNodePod]; ok {
		v := pod
		if res.host != nil && *res.host < v {
			v = *res.host
		}
		out.CrossNode = &v
	}
	if v, ok := canary[ProbeDNS]; ok {
		out.DNS = &v
	}
	if v, ok := canary[ProbeLargePayload]; ok {
		out.LargePayload = &v
	}
	return out
}

// Families returns kubepulse_probe_success_ratio, kubepulse_probe_latency_seconds and the probe
// attempt and failure counters: the
// agent's cross_node_host series and the local canary's re-exported ones.
func (p *Prober) Families() []metrics.Family {
	res := p.last.Load()
	node := p.cfg.NodeName
	ratio := metrics.ProbeSuccessRatio.Family()
	latency := metrics.ProbeLatencySeconds.Family()
	if res.host != nil {
		ratio.Samples = append(ratio.Samples, metrics.ProbeSuccessRatio.Sample(*res.host, node, ProbeCrossNodeHost, "agent"))
	}
	if p.cfg.CrossNode {
		latency.Samples = append(latency.Samples,
			metrics.ProbeLatencySeconds.HistogramSample(p.latency.Value(), node, ProbeCrossNodeHost))
	}
	if res.canary != nil {
		for _, probe := range slices.Sorted(maps.Keys(res.canary.Ratios)) {
			ratio.Samples = append(ratio.Samples,
				metrics.ProbeSuccessRatio.Sample(res.canary.Ratios[probe], node, probe, "canary"))
		}
		for _, probe := range slices.Sorted(maps.Keys(res.canary.Latency)) {
			latency.Samples = append(latency.Samples,
				metrics.ProbeLatencySeconds.HistogramSample(res.canary.Latency[probe], node, probe))
		}
	}
	own := p.tracker.Families(node) // attempts, failures: cross_node_host, source="agent"
	attempts, failures := own[0], own[1]
	if res.canary != nil {
		for _, probe := range slices.Sorted(maps.Keys(res.canary.Attempts)) {
			attempts.Samples = append(attempts.Samples,
				metrics.ProbeAttemptsTotal.Sample(res.canary.Attempts[probe], node, probe, "canary"))
		}
		for _, k := range slices.SortedFunc(maps.Keys(res.canary.Failures), func(a, b failKey) int {
			return strings.Compare(a.probe+"/"+a.reason, b.probe+"/"+b.reason)
		}) {
			failures.Samples = append(failures.Samples,
				metrics.ProbeFailuresTotal.Sample(res.canary.Failures[k], node, k.probe, "canary", k.reason))
		}
	}
	return []metrics.Family{ratio, latency, attempts, failures}
}
