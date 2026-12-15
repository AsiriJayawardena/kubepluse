package facts

import (
	"context"
	"log/slog"
	"slices"
	"sync/atomic"
	"time"

	"k8s.io/utils/clock"

	"kubepulse.example.io/agent/internal/kube"
)

// StatusWriter writes and reads the NodeFacts status (kube.StatusWriter).
type StatusWriter interface {
	Write(ctx context.Context, status map[string]any) error
	Status(ctx context.Context) (status map[string]any, found bool, err error)
}

// Reasons in State, which the NodeReport carries as its FactsPublished condition.
const (
	ReasonPending         = "Pending"
	ReasonPublished       = "Published"
	ReasonNodeUnavailable = "NodeUnavailable"
	ReasonPublishFailed   = "PublishFailed"
)

// DefaultCheckInterval is how often the publisher compares boot_id, the kubelet version and the
// static pod manifests with the published record, so a change is published without waiting for
// the full interval.
const DefaultCheckInterval = time.Minute

// Observation is what one check saw. The upgrade-window sub-system consumes it, so the Node and
// the host files are read once for both (agent-protocol.md, "Upgrade window marking").
type Observation struct {
	// Time is when the check ran.
	Time time.Time
	// Unschedulable is the Node's spec.unschedulable (cordoned).
	Unschedulable bool
	// KubeletVersion is status.nodeInfo.kubeletVersion; "" when unknown.
	KubeletVersion string
	// BootID is the host's boot ID; "" when unknown.
	BootID string
	// StaticPodImages are "component=image", sorted, from the latest collection in this process;
	// nil when unknown (static pods not read, or unreadable).
	StaticPodImages []string
}

// State is the outcome of the publisher's last attempt.
type State struct {
	// OK is true when the last attempt succeeded (published, or found the content unchanged).
	OK bool
	// Reason is one of the Reason* constants.
	Reason string
	// LastPublished is when the published content was last confirmed; zero before that.
	LastPublished time.Time
}

// PublisherConfig configures a Publisher.
type PublisherConfig struct {
	Collector *Collector
	// Nodes reads the agent's Node (status.nodeInfo).
	Nodes kube.NodeGetter
	// Writer writes the NodeFacts status.
	Writer   StatusWriter
	NodeName string
	// Interval is agent.facts.intervalMinutes: a full collection runs at least this often.
	Interval time.Duration
	// CheckInterval defaults to DefaultCheckInterval.
	CheckInterval time.Duration
	// Observe, when set, receives every check's Observation (after any collection), whether or
	// not the publish then succeeds. It must not block.
	Observe func(Observation)
	// Clock defaults to the real clock.
	Clock clock.WithTicker
	// Logger defaults to slog.Default().
	Logger *slog.Logger
}

// Publisher keeps the NodeFacts object of its node current. It collects at start, every
// Interval, and as soon as a check sees boot_id, the kubelet version or the static pod manifests
// change. Each collection reads the object once and writes only when the content (everything but
// collected_at) differs from it, so an unchanged node costs one cached Node read and a few local
// stats per check, one object read per Interval and no writes.
type Publisher struct {
	cfg PublisherConfig

	// Only Run's goroutine touches these.
	published   bool
	lastHash    string
	lastFull    time.Time
	lastBoot    string
	lastKubelet string
	lastStamp   string
	lastImages  []string

	state atomic.Pointer[State]
}

// NewPublisher returns a Publisher. It panics when a required field is missing.
func NewPublisher(cfg PublisherConfig) *Publisher {
	if cfg.Collector == nil || cfg.Nodes == nil || cfg.Writer == nil || cfg.Interval <= 0 {
		panic("facts: Collector, Nodes, Writer and a positive Interval are required")
	}
	if cfg.CheckInterval <= 0 {
		cfg.CheckInterval = DefaultCheckInterval
	}
	if cfg.Clock == nil {
		cfg.Clock = clock.RealClock{}
	}
	if cfg.Logger == nil {
		cfg.Logger = slog.Default()
	}
	p := &Publisher{cfg: cfg}
	p.state.Store(&State{Reason: ReasonPending})
	return p
}

// State returns the outcome of the last attempt.
func (p *Publisher) State() State { return *p.state.Load() }

// Run publishes until ctx is done. Failures are retried after 5 s, doubling up to CheckInterval.
func (p *Publisher) Run(ctx context.Context) {
	retry := 5 * time.Second
	for {
		wait := p.cfg.CheckInterval
		if err := p.tick(ctx); err != nil {
			if ctx.Err() != nil {
				return
			}
			p.cfg.Logger.Warn("node facts not published; retrying", "err", err, "retryIn", min(retry, wait))
			wait = min(retry, wait)
			retry *= 2
		} else {
			retry = 5 * time.Second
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

// tick runs one check and, when due, one collection.
func (p *Publisher) tick(ctx context.Context) error {
	now := p.cfg.Clock.Now()
	node, err := p.cfg.Nodes.GetNode(ctx)
	if err != nil {
		p.setState(false, ReasonNodeUnavailable)
		return err
	}
	boot := deref(p.cfg.Collector.BootID())
	kubelet := node.Status.NodeInfo.KubeletVersion
	stamp := p.cfg.Collector.StaticPodStamp()
	// The observation goes out after any collection below, so it carries this check's images.
	defer p.observe(now, node.Spec.Unschedulable, kubelet, boot)
	var why string
	switch {
	case !p.published:
		why = "start"
	case boot != p.lastBoot:
		why = "boot_id changed"
	case kubelet != p.lastKubelet:
		why = "kubelet version changed"
	case stamp != p.lastStamp:
		why = "static pod manifests changed"
	case now.Sub(p.lastFull) >= p.cfg.Interval:
		why = "interval"
	default:
		return nil
	}

	rec, notes := p.cfg.Collector.Collect(p.cfg.NodeName, node, now)
	p.lastImages = StaticPodImages(rec.StaticPods)
	status, err := rec.Status()
	if err != nil {
		p.setState(false, ReasonPublishFailed)
		return err
	}
	hash, err := contentHash(status)
	if err != nil {
		p.setState(false, ReasonPublishFailed)
		return err
	}
	// Compare with what the object holds (agent-protocol.md and crds.md: write only when the content
	// differs from the object). One read per collection, which runs at start, every Interval and on a
	// boot_id or kubelet change: unchanged facts are not rewritten after a restart, and a deleted or
	// edited object is restored within one Interval (the StatusWriter creates it on NotFound). When
	// the read fails, the hash of the last write stands in.
	if current, found, err := p.cfg.Writer.Status(ctx); err == nil {
		p.lastHash = ""
		if found {
			if h, err := contentHash(current); err == nil {
				p.lastHash = h
			}
		}
	}
	if hash != p.lastHash {
		if err := p.cfg.Writer.Write(ctx, status); err != nil {
			p.setState(false, ReasonPublishFailed)
			return err
		}
		p.lastHash = hash
		p.cfg.Logger.Info("node facts published", "reason", why, "unknownFacts", len(notes))
		for _, note := range notes {
			p.cfg.Logger.Debug("node facts note", "note", note)
		}
	}
	p.published = true
	p.lastFull = now
	p.lastBoot = boot
	p.lastKubelet = kubelet
	p.lastStamp = stamp
	p.setState(true, ReasonPublished)
	return nil
}

func (p *Publisher) observe(now time.Time, unschedulable bool, kubelet, boot string) {
	if p.cfg.Observe == nil {
		return
	}
	p.cfg.Observe(Observation{
		Time: now, Unschedulable: unschedulable, KubeletVersion: kubelet, BootID: boot,
		StaticPodImages: slices.Clone(p.lastImages),
	})
}

func (p *Publisher) setState(ok bool, reason string) {
	s := State{OK: ok, Reason: reason, LastPublished: p.state.Load().LastPublished}
	if ok {
		s.LastPublished = p.cfg.Clock.Now()
	}
	p.state.Store(&s)
}
