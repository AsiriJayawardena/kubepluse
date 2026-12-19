package probes

import (
	"context"
	"errors"
	"log/slog"
	"maps"
	"net"
	"slices"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"k8s.io/utils/clock"

	"kubepulse.example.io/agent/internal/logtpl"
	"kubepulse.example.io/agent/internal/metrics"
)

// Failure reasons (the "reason" label of kubepulse_probe_failures_total; agent-protocol.md,
// "Probe failures"). The set is fixed, so the label has bounded cardinality: no peer address or
// host name is ever a label value.
const (
	ReasonTimeout    = "timeout"
	ReasonDNS        = "dns"
	ReasonRefused    = "refused"
	ReasonHTTPStatus = "http_status"
	ReasonOther      = "other"
)

// Reasons lists every failure reason, in the order the metric exposes them.
var Reasons = []string{ReasonTimeout, ReasonDNS, ReasonRefused, ReasonHTTPStatus, ReasonOther}

// FailureLogInterval is the minimum gap between two log lines of one probe and reason.
const FailureLogInterval = 60 * time.Second

// maxLoggedError bounds the error text of a failure log line.
const maxLoggedError = 256

// HTTPStatusError is the error of a probe that got a status other than 200.
type HTTPStatusError struct{ Code int }

func (e *HTTPStatusError) Error() string { return "status " + strconv.Itoa(e.Code) }

// ErrNoAddresses is the DNS probe error for a lookup that succeeded without any address; it
// counts as reason "dns".
var ErrNoAddresses = errors.New("no addresses")

// Classify maps a probe error to one of Reasons. A timeout wins over everything else, so a DNS
// lookup that timed out reads "timeout" and one that got an answer such as NXDOMAIN reads "dns".
func Classify(err error) string {
	if err == nil {
		return ReasonOther
	}
	var se *HTTPStatusError
	if errors.As(err, &se) {
		return ReasonHTTPStatus
	}
	if errors.Is(err, context.DeadlineExceeded) {
		return ReasonTimeout
	}
	var ne net.Error
	if errors.As(err, &ne) && ne.Timeout() {
		return ReasonTimeout
	}
	var de *net.DNSError
	if errors.As(err, &de) || errors.Is(err, ErrNoAddresses) {
		return ReasonDNS
	}
	if errors.Is(err, syscall.ECONNREFUSED) || strings.Contains(strings.ToLower(err.Error()), "refused") {
		return ReasonRefused
	}
	return ReasonOther
}

type failKey struct{ probe, reason string }

// logLimit is the rate limiter of one probe and reason.
type logLimit struct {
	last       time.Time
	suppressed uint64
}

// Tracker counts probe attempts and failures per probe kind and reason and logs failures, at most
// once per probe and reason every FailureLogInterval. The counters are the cumulative series
// kubepulse_probe_attempts_total and kubepulse_probe_failures_total.
type Tracker struct {
	source string
	logger *slog.Logger
	clock  clock.PassiveClock
	masker *logtpl.Masker

	mu       sync.Mutex
	probes   map[string]bool
	attempts map[string]uint64
	failures map[failKey]uint64
	limits   map[failKey]*logLimit
}

// NewTracker returns a Tracker whose series carry the given source label ("agent" or "canary").
func NewTracker(source string, logger *slog.Logger, clk clock.PassiveClock) *Tracker {
	if logger == nil {
		logger = slog.Default()
	}
	if clk == nil {
		clk = clock.RealClock{}
	}
	return &Tracker{
		source:   source,
		logger:   logger,
		clock:    clk,
		masker:   logtpl.NewMasker([]string{"tokens"}, ""),
		probes:   map[string]bool{},
		attempts: map[string]uint64{},
		failures: map[failKey]uint64{},
		limits:   map[failKey]*logLimit{},
	}
}

// Register makes probe appear in the exposition (all counters at 0) before its first failure, so
// the first failure is an increase and not a new series.
func (t *Tracker) Register(probe string) {
	t.mu.Lock()
	t.probes[probe] = true
	t.mu.Unlock()
}

// Counts returns the attempts of probe and its failures by reason (a copy).
func (t *Tracker) Counts(probe string) (attempts uint64, failures map[string]uint64) {
	t.mu.Lock()
	defer t.mu.Unlock()
	failures = map[string]uint64{}
	for _, r := range Reasons {
		failures[r] = t.failures[failKey{probe, r}]
	}
	return t.attempts[probe], failures
}

// RoundRec records one round of one probe kind.
type RoundRec struct {
	t       *Tracker
	probe   string
	timeout time.Duration
	start   time.Time

	mu     sync.Mutex
	byWhy  map[string]int
	sample map[string]sampleFailure
}

type sampleFailure struct{ target, err string }

// Begin starts recording a round of probe, whose single probes are bounded by timeout.
func (t *Tracker) Begin(probe string, timeout time.Duration) *RoundRec {
	t.Register(probe)
	return &RoundRec{
		t: t, probe: probe, timeout: timeout, start: t.clock.Now(),
		byWhy: map[string]int{}, sample: map[string]sampleFailure{},
	}
}

// Wrap counts every call of fn as an attempt and every error as a failure of its reason. The
// result of fn is returned unchanged.
func (r *RoundRec) Wrap(fn ProbeFunc) ProbeFunc {
	return func(ctx context.Context, target string) (time.Duration, error) {
		d, err := fn(ctx, target)
		r.t.mu.Lock()
		r.t.attempts[r.probe]++
		r.t.mu.Unlock()
		if err != nil {
			r.fail(target, err)
		}
		return d, err
	}
}

func (r *RoundRec) fail(target string, err error) {
	reason := Classify(err)
	r.t.mu.Lock()
	r.t.failures[failKey{r.probe, reason}]++
	r.t.mu.Unlock()
	r.mu.Lock()
	r.byWhy[reason]++
	if _, ok := r.sample[reason]; !ok {
		r.sample[reason] = sampleFailure{target: target, err: err.Error()}
	}
	r.mu.Unlock()
}

// End finishes the round: for each reason that occurred it writes one log line, unless one was
// written for the same probe and reason within FailureLogInterval, in which case the failures
// are added to the suppressed count of the next line.
func (r *RoundRec) End(round Round) {
	r.mu.Lock()
	byWhy, sample := r.byWhy, r.sample
	r.mu.Unlock()
	if len(byWhy) == 0 {
		return
	}
	dur := r.t.clock.Since(r.start)
	now := r.t.clock.Now()
	for _, reason := range slices.Sorted(maps.Keys(byWhy)) {
		n := uint64(byWhy[reason]) //nolint:gosec // G115: a count of failures, never negative
		r.t.mu.Lock()
		k := failKey{r.probe, reason}
		lim := r.t.limits[k]
		if lim == nil {
			lim = &logLimit{}
			r.t.limits[k] = lim
		}
		if !lim.last.IsZero() && now.Sub(lim.last) < FailureLogInterval {
			lim.suppressed += n
			r.t.mu.Unlock()
			continue
		}
		suppressed := lim.suppressed
		lim.suppressed = 0
		lim.last = now
		r.t.mu.Unlock()

		s := sample[reason]
		msg := r.t.masker.Mask(s.err)
		if len(msg) > maxLoggedError {
			msg = msg[:maxLoggedError]
		}
		r.t.logger.Warn("probe failures",
			"probe", r.probe, "source", r.t.source, "reason", reason,
			"failed", n, "attempted", round.Attempted, "ok", round.OK, "skipped", round.Skipped,
			"round_ms", dur.Milliseconds(), "timeout_ms", r.timeout.Milliseconds(),
			"suppressed", suppressed, "sample_target", s.target, "sample_error", msg)
	}
}

// Families returns kubepulse_probe_attempts_total and kubepulse_probe_failures_total for the
// registered probes, labelled with node and this tracker's source. Every reason is exposed, at 0
// until it occurs.
func (t *Tracker) Families(node string) []metrics.Family {
	t.mu.Lock()
	defer t.mu.Unlock()
	att := metrics.ProbeAttemptsTotal.Family()
	fail := metrics.ProbeFailuresTotal.Family()
	for _, probe := range slices.Sorted(maps.Keys(t.probes)) {
		att.Samples = append(att.Samples, metrics.ProbeAttemptsTotal.Sample(float64(t.attempts[probe]), node, probe, t.source))
		for _, reason := range Reasons {
			fail.Samples = append(fail.Samples,
				metrics.ProbeFailuresTotal.Sample(float64(t.failures[failKey{probe, reason}]), node, probe, t.source, reason))
		}
	}
	return []metrics.Family{att, fail}
}
