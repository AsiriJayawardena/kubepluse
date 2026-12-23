package storeaddr

import (
	"context"
	"log/slog"
	"math/rand/v2"
	"net/netip"
	"sync"
	"sync/atomic"
	"time"

	apierrors "k8s.io/apimachinery/pkg/api/errors"
	corev1client "k8s.io/client-go/kubernetes/typed/core/v1"
	"k8s.io/utils/clock"

	"kubepulse.example.io/agent/internal/metrics"
)

// CheckInterval is how often the agent compares the store's Service with the address file. A
// ClusterIP is fixed for a Service's lifetime, so this only catches a Service deleted and created
// again (or a pod that started with the DNS URL); a slow check costs little.
const CheckInterval = 10 * time.Minute

// WatcherConfig configures a Watcher.
type WatcherConfig struct {
	// File is the address file the store-endpoint init container wrote. Required.
	File string
	// Services, Namespace and Name locate the store's Service. With an empty Name or nil Services
	// the Watcher only reports the file and never calls the API.
	Services        corev1client.ServicesGetter
	Namespace, Name string
	// NodeName labels the metrics.
	NodeName string
	// Interval between checks; defaults to CheckInterval. Each wait is drawn from
	// [0.9, 1.1] × Interval, so agents started together spread their reads out.
	Interval time.Duration
	// Timeout bounds one lookup; defaults to DefaultTimeout.
	Timeout time.Duration
	// RestartHint is the command the stale warning suggests.
	RestartHint string
	// Clock defaults to the real clock.
	Clock clock.Clock
	// Rand returns a number in [0, 1) for jitter; defaults to math/rand/v2.
	Rand func() float64
	// Logger defaults to slog.Default().
	Logger *slog.Logger
}

// Watcher reports how the otelcol sidecar addresses the store (kubepulse_agent_remote_write_address)
// and whether the store's Service still matches (kubepulse_agent_remote_write_address_stale).
type Watcher struct {
	cfg WatcherConfig
	// addr is the file's content; ok is false when it could not be read.
	addr Address
	ok   bool
	// rewritable is false when the file holds a URL the rule never rewrites for this Service (https,
	// or a host that names another Service): then no Service read could make it stale.
	rewritable bool

	stale atomic.Bool

	mu      sync.Mutex // guards lastErr (check runs on Run's goroutine; tests call it directly)
	lastErr string
}

// NewWatcher reads the address file and returns the Watcher. A missing or unreadable file is
// logged once; the Watcher then exports nothing and checks nothing.
func NewWatcher(cfg WatcherConfig) *Watcher {
	if cfg.Interval <= 0 {
		cfg.Interval = CheckInterval
	}
	if cfg.Timeout <= 0 {
		cfg.Timeout = DefaultTimeout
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
	w := &Watcher{cfg: cfg}
	a, err := ReadAddress(cfg.File)
	if err != nil {
		cfg.Logger.Warn("cannot read the remote-write address file; the address metrics are off "+
			"(the store-endpoint init container writes it at pod start)", "file", cfg.File, "err", err)
		return w
	}
	w.addr, w.ok = a, true
	// An address in the file was rewritten from a matching URL; a DNS URL must pass the same
	// precheck as Resolve (http, a host naming this Service) before a Service read can matter.
	w.rewritable = a.Mode == ModeService || precheck(a.url, cfg.Namespace, cfg.Name) == ""
	attrs := []any{"mode", a.Mode, "checks", w.Checks()}
	if !w.rewritable && cfg.Name != "" {
		attrs = append(attrs, "reason", precheck(a.url, cfg.Namespace, cfg.Name))
	}
	cfg.Logger.Info("remote-write address", attrs...)
	return w
}

// Checks reports whether Run compares the Service with the file: the file was read, a Service is
// configured, and the file's URL is one the rule could rewrite for it.
func (w *Watcher) Checks() bool {
	return w.ok && w.rewritable && w.cfg.Services != nil && w.cfg.Name != ""
}

// Run checks the Service every interval until ctx is done. The first check waits one interval:
// the init container has just resolved the address. Without checks it only waits for ctx, so the
// supervisor never restarts it.
func (w *Watcher) Run(ctx context.Context) {
	if !w.Checks() {
		<-ctx.Done()
		return
	}
	for {
		t := w.cfg.Clock.NewTimer(w.wait())
		select {
		case <-ctx.Done():
			t.Stop()
			return
		case <-t.C():
		}
		w.check(ctx)
	}
}

// wait returns one jittered interval in [0.9, 1.1) × Interval.
func (w *Watcher) wait() time.Duration {
	return time.Duration(float64(w.cfg.Interval) * (0.9 + 0.2*w.cfg.Rand()))
}

// check gets the Service (transient errors retried within Timeout) and updates the stale flag. A
// failed lookup other than not found keeps the last value.
func (w *Watcher) check(ctx context.Context) {
	ctx, cancel := context.WithTimeout(ctx, w.cfg.Timeout)
	defer cancel()
	log := w.cfg.Logger
	var want netip.Addr // invalid: the rule gives the DNS URL
	svc, _, err := lookup(ctx, w.cfg.Services, w.cfg.Namespace, w.cfg.Name)
	switch {
	case err == nil:
		want, _ = serviceAddress(svc, w.addr.Port)
	case apierrors.IsNotFound(err):
	default:
		reason := reasonOf(err)
		w.mu.Lock()
		repeat := reason == w.lastErr
		w.lastErr = reason
		w.mu.Unlock()
		if !repeat {
			log.Warn("cannot check the metrics store's Service; keeping the last result",
				"namespace", w.cfg.Namespace, "service", w.cfg.Name, "reason", reason)
		}
		log.Debug("Service check failed", "err", err)
		return
	}
	w.mu.Lock()
	w.lastErr = ""
	w.mu.Unlock()

	stale := want != w.addr.Host // equal when both are invalid: DNS file, DNS rule
	was := w.stale.Swap(stale)
	wantMode := ModeDNS
	if want.IsValid() {
		wantMode = ModeService
	}
	log.Debug("remote-write address check", "file_address", w.addr.Host.String(), "service_address", want.String())
	switch {
	case stale && !was:
		log.Warn("the remote-write address no longer matches the metrics store's Service; restart the agent pods "+
			"to resolve it again", "namespace", w.cfg.Namespace, "service", w.cfg.Name,
			"mode", w.addr.Mode, "service_mode", wantMode, "restart", w.cfg.RestartHint)
	case !stale && was:
		log.Info("the remote-write address matches the metrics store's Service again",
			"namespace", w.cfg.Namespace, "service", w.cfg.Name, "mode", w.addr.Mode)
	}
}

// Families returns kubepulse_agent_remote_write_address, and kubepulse_agent_remote_write_address_stale
// while the Service is checked. Nothing when the file could not be read.
func (w *Watcher) Families() []metrics.Family {
	if !w.ok {
		return nil
	}
	d := metrics.AgentRemoteWriteAddress
	f := d.Family()
	for _, m := range []string{ModeService, ModeDNS} {
		v := 0.0
		if m == w.addr.Mode {
			v = 1
		}
		f.Samples = append(f.Samples, d.Sample(v, w.cfg.NodeName, m))
	}
	out := []metrics.Family{f}
	if w.Checks() {
		s := metrics.AgentRemoteWriteAddressStale
		sf := s.Family()
		v := 0.0
		if w.stale.Load() {
			v = 1
		}
		sf.Samples = []metrics.Sample{s.Sample(v, w.cfg.NodeName)}
		out = append(out, sf)
	}
	return out
}
