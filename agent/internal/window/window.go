// Package window marks upgrade windows (docs/specs/agent-protocol.md, "Upgrade window marking").
//
// Four reasons open a window:
//
//	cordoned                  while the Node is cordoned (spec.unschedulable)
//	kubelet-version-changed   for 15 minutes after the kubelet version changed
//	boot-id-changed           for 15 minutes after boot_id changed (a reboot)
//	static-pod-image-changed  for 15 minutes after a static-pod image changed
//
// A reason stays listed until 10 minutes after it stopped holding, and the window is active while
// any reason is listed, so it clears 10 minutes after none holds. Since is when the window became
// active. The inputs come from the facts publisher's per-minute check, so the Node and the host
// files are read once for both sub-systems.
//
// The state (last inputs, reason times, window start) is kept in <stateDir>/window.json and
// reloaded at start, so a reboot or an agent restart is still compared with what the agent saw
// before, and a window survives the restart.
package window

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io/fs"
	"log/slog"
	"os"
	"path/filepath"
	"slices"
	"sync"
	"time"

	"k8s.io/utils/clock"

	"kubepulse.example.io/agent/internal/metrics"
)

// Reasons, in the order they are listed.
const (
	ReasonCordoned              = "cordoned"
	ReasonKubeletVersionChanged = "kubelet-version-changed"
	ReasonBootIDChanged         = "boot-id-changed"
	ReasonStaticPodImageChanged = "static-pod-image-changed"
)

// Reasons are all reasons in listing order.
var Reasons = []string{ReasonCordoned, ReasonKubeletVersionChanged, ReasonBootIDChanged, ReasonStaticPodImageChanged}

// Timing rules of the spec.
const (
	// ChangeHold is how long a kubelet, boot_id or static-pod image change holds.
	ChangeHold = 15 * time.Minute
	// ClearAfter is how long a reason stays listed after it stopped holding.
	ClearAfter = 10 * time.Minute
	// DefaultEvalInterval is how often Run re-evaluates expiries.
	DefaultEvalInterval = 10 * time.Second
	// StateFile is the file name under the state directory.
	StateFile    = "window.json"
	stateVersion = 1
)

// Observation is one check of the inputs.
type Observation struct {
	Time            time.Time
	Cordoned        bool
	KubeletVersion  string   // "" when unknown
	BootID          string   // "" when unknown
	StaticPodImages []string // "component=image", sorted; nil when unknown
}

// Status is the window as the NodeReport carries it.
type Status struct {
	Active  bool
	Since   time.Time // zero when inactive
	Reasons []string  // listed reasons, in Reasons order; empty when inactive
}

func (s Status) equal(o Status) bool {
	return s.Active == o.Active && s.Since.Equal(o.Since) && slices.Equal(s.Reasons, o.Reasons)
}

// reasonState is one reason's episode: Since is when it began holding (zero when not listed);
// Until is when it stops or stopped holding (zero while a level reason holds).
type reasonState struct {
	Since time.Time `json:"since"`
	Until time.Time `json:"until,omitempty"`
}

func (r reasonState) listed(now time.Time) bool {
	return !r.Since.IsZero() && (r.Until.IsZero() || now.Before(r.Until.Add(ClearAfter)))
}

// lastInputs are the inputs changes are detected against.
type lastInputs struct {
	KubeletVersion  string   `json:"kubeletVersion,omitempty"`
	BootID          string   `json:"bootID,omitempty"`
	StaticPodImages []string `json:"staticPodImages,omitempty"`
	HasImages       bool     `json:"hasImages,omitempty"`
}

// state is persisted as JSON.
type state struct {
	Version int                    `json:"version"`
	Node    string                 `json:"node"`
	Last    lastInputs             `json:"last"`
	Reasons map[string]reasonState `json:"reasons,omitempty"`
	Since   time.Time              `json:"since,omitempty"`
}

// Config configures a Window.
type Config struct {
	// NodeName labels the metric and guards the state file against another node's.
	NodeName string
	// StateDir is the agent's read-write directory; "" keeps the state in memory only.
	StateDir string
	// OnChange, when set, is called after the status changes. It must not block.
	OnChange func()
	// EvalInterval defaults to DefaultEvalInterval.
	EvalInterval time.Duration
	// Clock defaults to the real clock; Logger to slog.Default().
	Clock  clock.WithTicker
	Logger *slog.Logger
}

// Window is the upgrade-window sub-system. It is safe for concurrent use.
type Window struct {
	cfg Config

	mu        sync.Mutex
	st        state
	known     bool   // an observation arrived or a state was loaded
	saved     []byte // the last state written to disk
	notified  Status
	saveError bool
}

// New returns a Window, loading the persisted state when it exists and belongs to NodeName.
func New(cfg Config) *Window {
	if cfg.EvalInterval <= 0 {
		cfg.EvalInterval = DefaultEvalInterval
	}
	if cfg.Clock == nil {
		cfg.Clock = clock.RealClock{}
	}
	if cfg.Logger == nil {
		cfg.Logger = slog.Default()
	}
	w := &Window{cfg: cfg, st: state{Version: stateVersion, Node: cfg.NodeName}}
	w.load()
	w.notified = w.evaluate(cfg.Clock.Now())
	return w
}

func (w *Window) path() string {
	if w.cfg.StateDir == "" {
		return ""
	}
	return filepath.Join(w.cfg.StateDir, StateFile)
}

func (w *Window) load() {
	p := w.path()
	if p == "" {
		return
	}
	b, err := os.ReadFile(p) //nolint:gosec // G304: fixed file under the configured state directory
	if errors.Is(err, fs.ErrNotExist) {
		return
	}
	if err != nil {
		w.cfg.Logger.Warn("upgrade-window state unreadable; starting fresh", "file", p, "err", err)
		return
	}
	var st state
	if err := json.Unmarshal(b, &st); err != nil || st.Version != stateVersion || st.Node != w.cfg.NodeName {
		w.cfg.Logger.Warn("upgrade-window state ignored (corrupt, another version or another node); starting fresh", "file", p)
		return
	}
	w.st, w.known, w.saved = st, true, b
	w.cfg.Logger.Info("upgrade-window state restored", "file", p)
}

// Observe applies one observation of the inputs.
func (w *Window) Observe(o Observation) {
	w.mu.Lock()
	// Expire what ended before this observation first, so a reason that starts now opens a new
	// window rather than extending one that already closed.
	w.evaluate(o.Time)
	w.apply(o)
	w.known = true
	st := w.evaluate(o.Time)
	w.persist()
	notify := w.markNotified(st)
	w.mu.Unlock()
	if notify && w.cfg.OnChange != nil {
		w.cfg.OnChange()
	}
}

func (w *Window) apply(o Observation) {
	t := o.Time
	last := &w.st.Last
	if o.Cordoned {
		w.hold(ReasonCordoned, t)
	} else {
		w.release(ReasonCordoned, t)
	}
	if o.KubeletVersion != "" {
		if last.KubeletVersion != "" && last.KubeletVersion != o.KubeletVersion {
			w.change(ReasonKubeletVersionChanged, t)
			w.cfg.Logger.Info("kubelet version changed", "from", last.KubeletVersion, "to", o.KubeletVersion)
		}
		last.KubeletVersion = o.KubeletVersion
	}
	if o.BootID != "" {
		if last.BootID != "" && last.BootID != o.BootID {
			w.change(ReasonBootIDChanged, t)
			w.cfg.Logger.Info("boot_id changed: the node rebooted")
		}
		last.BootID = o.BootID
	}
	if o.StaticPodImages != nil {
		if last.HasImages && !slices.Equal(last.StaticPodImages, o.StaticPodImages) {
			w.change(ReasonStaticPodImageChanged, t)
			w.cfg.Logger.Info("static-pod images changed", "images", o.StaticPodImages)
		}
		last.StaticPodImages, last.HasImages = slices.Clone(o.StaticPodImages), true
	}
}

func (w *Window) reason(name string) reasonState {
	return w.st.Reasons[name]
}

func (w *Window) setReason(name string, r reasonState) {
	if w.st.Reasons == nil {
		w.st.Reasons = map[string]reasonState{}
	}
	w.st.Reasons[name] = r
}

// hold marks a level reason as holding from t.
func (w *Window) hold(name string, t time.Time) {
	r := w.reason(name)
	if !r.listed(t) {
		r.Since = t
	}
	r.Until = time.Time{}
	w.setReason(name, r)
}

// release ends a holding level reason at t.
func (w *Window) release(name string, t time.Time) {
	r := w.reason(name)
	if !r.Since.IsZero() && r.Until.IsZero() {
		r.Until = t
		w.setReason(name, r)
	}
}

// change marks a change reason as holding from t for ChangeHold.
func (w *Window) change(name string, t time.Time) {
	r := w.reason(name)
	if !r.listed(t) {
		r.Since = t
	}
	r.Until = t.Add(ChangeHold)
	w.setReason(name, r)
}

// evaluate drops reasons no longer listed at now, maintains the window start and returns the
// status. Callers hold mu (or own w exclusively).
func (w *Window) evaluate(now time.Time) Status {
	var listed []string
	var earliest time.Time
	for _, name := range Reasons {
		r, ok := w.st.Reasons[name]
		if !ok {
			continue
		}
		if !r.listed(now) {
			delete(w.st.Reasons, name)
			continue
		}
		listed = append(listed, name)
		if earliest.IsZero() || r.Since.Before(earliest) {
			earliest = r.Since
		}
	}
	if len(listed) == 0 {
		w.st.Since = time.Time{}
		return Status{Reasons: []string{}}
	}
	if w.st.Since.IsZero() {
		w.st.Since = earliest
	}
	return Status{Active: true, Since: w.st.Since, Reasons: listed}
}

func (w *Window) markNotified(st Status) bool {
	if st.equal(w.notified) {
		return false
	}
	w.notified = st
	if st.Active {
		w.cfg.Logger.Info("upgrade window", "active", true, "since", st.Since.UTC().Format(time.RFC3339), "reasons", st.Reasons)
	} else {
		w.cfg.Logger.Info("upgrade window cleared")
	}
	return true
}

// persist writes the state when it changed since the last write. Failures are logged once and
// leave the in-memory state authoritative.
func (w *Window) persist() {
	p := w.path()
	if p == "" {
		return
	}
	b, err := json.Marshal(w.st)
	if err != nil || bytes.Equal(b, w.saved) {
		return
	}
	if err := writeAtomic(p, b); err != nil {
		if !w.saveError {
			w.cfg.Logger.Warn("upgrade-window state not saved; a restart will forget the current window", "file", p, "err", err)
		}
		w.saveError = true
		return
	}
	w.saveError = false
	w.saved = b
}

func writeAtomic(path string, b []byte) error {
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, b, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// Run re-evaluates the window every EvalInterval until ctx is done, so expiries are noticed
// between observations.
func (w *Window) Run(ctx context.Context) {
	for {
		t := w.cfg.Clock.NewTimer(w.cfg.EvalInterval)
		select {
		case <-ctx.Done():
			t.Stop()
			return
		case <-t.C():
		}
		w.mu.Lock()
		st := w.evaluate(w.cfg.Clock.Now())
		w.persist()
		notify := w.markNotified(st)
		w.mu.Unlock()
		if notify && w.cfg.OnChange != nil {
			w.cfg.OnChange()
		}
	}
}

// Status returns the window at the current time, and false before anything is known (no
// observation yet and no restored state), when the NodeReport omits the section.
func (w *Window) Status() (Status, bool) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if !w.known {
		return Status{}, false
	}
	return w.evaluate(w.cfg.Clock.Now()), true
}

// Family returns kubepulse_upgrade_window: one series per reason, 1 while it is listed.
func (w *Window) Family() metrics.Family {
	d := metrics.UpgradeWindow
	f := d.Family()
	st, ok := w.Status()
	if !ok {
		return f
	}
	for _, r := range Reasons {
		v := 0.0
		if slices.Contains(st.Reasons, r) {
			v = 1
		}
		f.Samples = append(f.Samples, d.Sample(v, w.cfg.NodeName, r))
	}
	return f
}
