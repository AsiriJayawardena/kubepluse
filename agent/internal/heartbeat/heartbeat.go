// Package heartbeat renews the Lease kubepulse-agent-<node> in the agent's namespace every
// agent.heartbeatSeconds (docs/specs/crds.md, "NodeReport"; docs/specs/agent-protocol.md).
//
// It uses its own client and rate limiter and never waits on another sub-system. Each wait is
// drawn from [0.9, 1.0] of the interval, so renewals are never later than the interval and
// agents started together spread out. On failure it retries with exponential backoff (1 s,
// doubling, capped at the interval) and counts kubepulse_agent_heartbeat_failures_total. Core
// marks a node silent when the Lease's renewTime is older than three intervals.
//
// Steady state costs one request per renewal: the last Lease returned by the API server is
// kept and updated in place; a conflict or a missing Lease falls back to get and create.
//
// In large-cluster mode the interval grows with the node count (package largecluster). Each
// renewal reads the effective interval once and uses it both for what it writes
// (spec.leaseDurationSeconds = 3 × the interval, and the annotation
// kubepulse.example.io/heartbeat-seconds) and for the wait that follows, so the Lease always
// states the silence threshold that applies until the next renewal: a longer interval takes
// effect only after a renewal has announced it.
package heartbeat

import (
	"context"
	"errors"
	"log/slog"
	"math"
	"math/rand/v2"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	coordinationv1 "k8s.io/api/coordination/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	coordinationv1client "k8s.io/client-go/kubernetes/typed/coordination/v1"
	"k8s.io/utils/clock"

	"kubepulse.example.io/agent/internal/kube"
	"kubepulse.example.io/agent/internal/metrics"
)

// Labels set on the Lease when the agent creates it.
var leaseLabels = map[string]string{
	"app.kubernetes.io/name":      "kubepulse-agent",
	"app.kubernetes.io/component": "heartbeat",
}

// IntervalAnnotation carries the effective heartbeat interval in whole seconds on the Lease
// (agent-protocol.md, "Large-cluster mode"), so readers need not divide leaseDurationSeconds.
const IntervalAnnotation = "kubepulse.example.io/heartbeat-seconds"

const (
	// leaseDurationFactor sets spec.leaseDurationSeconds to the silence threshold core uses.
	leaseDurationFactor = 3
	jitterFraction      = 0.1
	minBackoff          = time.Second
	maxRequestTimeout   = 10 * time.Second
	minRequestTimeout   = time.Second
)

// Config configures a Heartbeat.
type Config struct {
	// Leases is the heartbeat's own coordination client.
	Leases coordinationv1client.LeasesGetter
	// Nodes reads the Node for the Lease's owner reference when the Lease is created. Optional:
	// when nil or failing, the Lease is created without an owner.
	Nodes kube.NodeGetter
	// Namespace and Name locate the Lease.
	Namespace, Name string
	// NodeName is the Lease's holderIdentity.
	NodeName string
	// Interval is the renewal interval (agent.heartbeatSeconds).
	Interval time.Duration
	// Effective, when set, returns the interval to use from the next renewal on (large-cluster
	// mode). A result that is not positive falls back to Interval.
	Effective func() time.Duration
	// Clock defaults to the real clock.
	Clock clock.WithTicker
	// Rand returns a number in [0, 1) for jitter; defaults to math/rand/v2.
	Rand func() float64
	// Logger defaults to slog.Default().
	Logger *slog.Logger
}

// Heartbeat renews the heartbeat Lease.
type Heartbeat struct {
	cfg Config

	// lease is the last Lease returned by the API server. Only Run's goroutine touches it.
	lease *coordinationv1.Lease
	// cur is the interval of the renewal in progress, read once per renewal (zero outside Run:
	// the current interval then).
	cur time.Duration

	failures    atomic.Uint64
	latencyNs   atomic.Int64
	lastSuccess atomic.Int64 // Unix nanoseconds; 0 before the first success
	failing     bool

	firstOnce sync.Once
	first     chan struct{}
}

// New returns a Heartbeat. It panics when Leases is nil or Interval is not positive, which are
// programming errors.
func New(cfg Config) *Heartbeat {
	if cfg.Leases == nil || cfg.Interval <= 0 {
		panic("heartbeat: Leases and a positive Interval are required")
	}
	if cfg.Clock == nil {
		cfg.Clock = clock.RealClock{}
	}
	if cfg.Rand == nil {
		cfg.Rand = rand.Float64 // jitter only; no security property depends on it
	}
	if cfg.Logger == nil {
		cfg.Logger = slog.Default()
	}
	return &Heartbeat{cfg: cfg, first: make(chan struct{})}
}

// Run renews the Lease until ctx is done.
func (h *Heartbeat) Run(ctx context.Context) {
	attempt := 0
	for {
		// One interval per renewal: what the Lease announces is what the next wait uses.
		iv := h.interval()
		h.cur = iv
		rctx, cancel := context.WithTimeout(ctx, requestTimeout(iv))
		err := h.renew(rctx)
		cancel()
		h.firstOnce.Do(func() { close(h.first) })
		if ctx.Err() != nil {
			return
		}
		var wait time.Duration
		if err != nil {
			h.failures.Add(1)
			if !h.failing {
				h.cfg.Logger.Warn("heartbeat renewal failed; retrying with backoff", "lease", h.cfg.Name, "err", err)
			} else {
				h.cfg.Logger.Debug("heartbeat renewal failed", "lease", h.cfg.Name, "err", err)
			}
			h.failing = true
			wait = h.backoff(attempt, iv)
			attempt++
		} else {
			if h.failing {
				h.cfg.Logger.Info("heartbeat renewal recovered", "lease", h.cfg.Name, "failedAttempts", attempt)
			}
			h.failing = false
			attempt = 0
			wait = h.jitter(iv)
		}
		t := h.cfg.Clock.NewTimer(wait)
		select {
		case <-ctx.Done():
			t.Stop()
			return
		case <-t.C():
		}
	}
}

// FirstAttempt is closed when the first renewal attempt has finished, successful or not.
func (h *Heartbeat) FirstAttempt() <-chan struct{} { return h.first }

// Failures is the number of failed renewals.
func (h *Heartbeat) Failures() uint64 { return h.failures.Load() }

// LastLatency is the round-trip time of the last successful renewal request.
func (h *Heartbeat) LastLatency() (time.Duration, bool) {
	if h.lastSuccess.Load() == 0 {
		return 0, false
	}
	return time.Duration(h.latencyNs.Load()), true
}

// Family returns kubepulse_agent_heartbeat_failures_total for node.
func (h *Heartbeat) Family(node string) metrics.Family {
	d := metrics.AgentHeartbeatFailuresTotal
	f := d.Family()
	f.Samples = []metrics.Sample{d.Sample(float64(h.Failures()), node)}
	return f
}

// renew makes one renewal attempt.
func (h *Heartbeat) renew(ctx context.Context) error {
	leases := h.cfg.Leases.Leases(h.cfg.Namespace)
	if h.lease != nil {
		l := h.lease.DeepCopy()
		h.setSpec(l)
		got, err := h.timed(func() (*coordinationv1.Lease, error) {
			return leases.Update(ctx, l, metav1.UpdateOptions{FieldManager: kube.FieldManager})
		})
		if err == nil {
			h.lease = got
			return nil
		}
		h.lease = nil
		if !apierrors.IsConflict(err) && !apierrors.IsNotFound(err) {
			return err
		}
	}

	current, err := leases.Get(ctx, h.cfg.Name, metav1.GetOptions{})
	if apierrors.IsNotFound(err) {
		l := h.newLease(ctx)
		got, err := h.timed(func() (*coordinationv1.Lease, error) {
			return leases.Create(ctx, l, metav1.CreateOptions{FieldManager: kube.FieldManager})
		})
		if err != nil {
			return err
		}
		h.lease = got
		return nil
	}
	if err != nil {
		return err
	}
	l := current.DeepCopy()
	h.setSpec(l)
	got, err := h.timed(func() (*coordinationv1.Lease, error) {
		return leases.Update(ctx, l, metav1.UpdateOptions{FieldManager: kube.FieldManager})
	})
	if err != nil {
		return err
	}
	h.lease = got
	return nil
}

// timed runs a write and records its latency and the time of success.
func (h *Heartbeat) timed(write func() (*coordinationv1.Lease, error)) (*coordinationv1.Lease, error) {
	start := h.cfg.Clock.Now()
	got, err := write()
	if err != nil {
		return nil, err
	}
	if got == nil {
		return nil, errors.New("heartbeat: API server returned no Lease")
	}
	h.latencyNs.Store(int64(h.cfg.Clock.Since(start)))
	h.lastSuccess.Store(h.cfg.Clock.Now().UnixNano())
	return got, nil
}

func (h *Heartbeat) newLease(ctx context.Context) *coordinationv1.Lease {
	l := &coordinationv1.Lease{
		ObjectMeta: metav1.ObjectMeta{Name: h.cfg.Name, Namespace: h.cfg.Namespace, Labels: leaseLabels},
	}
	if h.cfg.Nodes != nil {
		if node, err := h.cfg.Nodes.GetNode(ctx); err == nil {
			l.OwnerReferences = []metav1.OwnerReference{kube.NodeOwner(node)}
		} else {
			h.cfg.Logger.Debug("creating the heartbeat Lease without an owner reference", "err", err)
		}
	}
	now := metav1.NewMicroTime(h.cfg.Clock.Now())
	l.Spec.AcquireTime = &now
	h.setSpec(l)
	return l
}

func (h *Heartbeat) setSpec(l *coordinationv1.Lease) {
	holder := h.cfg.NodeName
	iv := h.cur
	if iv <= 0 {
		iv = h.interval()
	}
	duration := leaseDurationSeconds(iv)
	now := metav1.NewMicroTime(h.cfg.Clock.Now())
	l.Spec.HolderIdentity = &holder
	l.Spec.LeaseDurationSeconds = &duration
	l.Spec.RenewTime = &now
	if l.Spec.AcquireTime == nil {
		l.Spec.AcquireTime = &now
	}
	if l.Annotations == nil {
		l.Annotations = map[string]string{}
	}
	l.Annotations[IntervalAnnotation] = strconv.FormatInt(int64(math.Ceil(iv.Seconds())), 10)
}

// interval returns the effective interval: Effective's when set and positive, else Interval.
func (h *Heartbeat) interval() time.Duration {
	if h.cfg.Effective != nil {
		if d := h.cfg.Effective(); d > 0 {
			return d
		}
	}
	return h.cfg.Interval
}

// jitter returns d scaled into [1-jitterFraction, 1].
func (h *Heartbeat) jitter(d time.Duration) time.Duration {
	return time.Duration(float64(d) * (1 - jitterFraction*h.cfg.Rand()))
}

// backoff returns the wait after the attempt-th consecutive failure (0-based): 1 s doubling,
// capped at the interval, then jittered.
func (h *Heartbeat) backoff(attempt int, interval time.Duration) time.Duration {
	d := interval
	if attempt < 16 {
		if b := minBackoff << attempt; b < d {
			d = b
		}
	}
	return h.jitter(d)
}

func requestTimeout(interval time.Duration) time.Duration {
	return min(max(interval, minRequestTimeout), maxRequestTimeout)
}

func leaseDurationSeconds(interval time.Duration) int32 {
	s := math.Ceil(interval.Seconds() * leaseDurationFactor)
	return int32(min(max(s, 1), math.MaxInt32))
}
