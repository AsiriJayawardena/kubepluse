package window

import (
	"bytes"
	"context"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	testingclock "k8s.io/utils/clock/testing"

	"kubepulse.example.io/agent/internal/metrics"
)

var t0 = time.Date(2026, 12, 15, 10, 0, 0, 0, time.UTC)

func discard() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

func newWindow(fc *testingclock.FakeClock, dir string, onChange func()) *Window {
	return New(Config{NodeName: "worker-1", StateDir: dir, OnChange: onChange, Clock: fc, Logger: discard()})
}

// obs builds an observation at t0+m minutes.
type obs struct {
	m       time.Duration
	cordon  bool
	kubelet string
	boot    string
	images  []string
}

func (o obs) at() Observation {
	return Observation{Time: t0.Add(o.m), Cordoned: o.cordon, KubeletVersion: o.kubelet, BootID: o.boot, StaticPodImages: o.images}
}

func TestWindowRules(t *testing.T) {
	mn := time.Minute
	images := []string{"kube-apiserver=registry.k8s.io/kube-apiserver:v1.31.4"}
	upgraded := []string{"kube-apiserver=registry.k8s.io/kube-apiserver:v1.32.0"}
	type check struct {
		m       time.Duration
		active  bool
		since   time.Duration // offset from t0 when active
		reasons []string
	}
	tests := []struct {
		name   string
		obs    []obs
		checks []check
	}{
		{
			name: "baseline only: nothing changed",
			obs:  []obs{{m: 0, kubelet: "v1.31.4", boot: "b1", images: images}, {m: mn, kubelet: "v1.31.4", boot: "b1", images: images}},
			checks: []check{
				{m: 2 * mn},
			},
		},
		{
			name: "cordon holds while cordoned and clears 10 minutes after uncordon",
			obs:  []obs{{m: 0, kubelet: "v1.31.4"}, {m: 5 * mn, cordon: true}, {m: 30 * mn, cordon: true}, {m: 35 * mn}},
			checks: []check{
				{m: 4 * mn},
				{m: 5 * mn, active: true, since: 5 * mn, reasons: []string{ReasonCordoned}},
				{m: 44*mn + 59*time.Second, active: true, since: 5 * mn, reasons: []string{ReasonCordoned}},
				{m: 45 * mn},
			},
		},
		{
			name: "kubelet change holds 15 minutes, then 10 more",
			obs:  []obs{{m: 0, kubelet: "v1.31.4"}, {m: 3 * mn, kubelet: ""}, {m: 4 * mn, kubelet: "v1.32.0"}},
			checks: []check{
				{m: 3 * mn},
				{m: 4 * mn, active: true, since: 4 * mn, reasons: []string{ReasonKubeletVersionChanged}},
				{m: 28*mn + 59*time.Second, active: true, since: 4 * mn, reasons: []string{ReasonKubeletVersionChanged}},
				{m: 29 * mn},
			},
		},
		{
			name: "reboot",
			obs:  []obs{{m: 0, boot: "b1"}, {m: 10 * mn, boot: "b2"}},
			checks: []check{
				{m: 10 * mn, active: true, since: 10 * mn, reasons: []string{ReasonBootIDChanged}},
				{m: 35 * mn},
			},
		},
		{
			name: "static-pod image change; unknown images are ignored",
			obs:  []obs{{m: 0, images: images}, {m: mn, images: nil}, {m: 2 * mn, images: upgraded}},
			checks: []check{
				{m: mn},
				{m: 2 * mn, active: true, since: 2 * mn, reasons: []string{ReasonStaticPodImageChanged}},
				{m: 27 * mn},
			},
		},
		{
			name: "a kubeadm node upgrade: overlapping reasons keep one window",
			obs: []obs{
				{m: 0, kubelet: "v1.31.4", boot: "b1"},
				{m: 2 * mn, cordon: true, kubelet: "v1.31.4", boot: "b1"},
				{m: 6 * mn, cordon: true, kubelet: "v1.32.0", boot: "b1"},
				{m: 9 * mn, kubelet: "v1.32.0", boot: "b1"},
			},
			checks: []check{
				{m: 6 * mn, active: true, since: 2 * mn, reasons: []string{ReasonCordoned, ReasonKubeletVersionChanged}},
				{m: 18 * mn, active: true, since: 2 * mn, reasons: []string{ReasonCordoned, ReasonKubeletVersionChanged}},
				{m: 19 * mn, active: true, since: 2 * mn, reasons: []string{ReasonKubeletVersionChanged}},
				{m: 30*mn + 59*time.Second, active: true, since: 2 * mn, reasons: []string{ReasonKubeletVersionChanged}},
				{m: 31 * mn},
			},
		},
		{
			name: "a second change extends the hold but keeps the start",
			obs:  []obs{{m: 0, kubelet: "v1"}, {m: mn, kubelet: "v2"}, {m: 10 * mn, kubelet: "v3"}},
			checks: []check{
				{m: 30 * mn, active: true, since: mn, reasons: []string{ReasonKubeletVersionChanged}},
				{m: 35 * mn},
			},
		},
		{
			name: "a reason after the window closed opens a new one",
			obs:  []obs{{m: 0, cordon: true}, {m: mn}, {m: 20 * mn, cordon: true}},
			checks: []check{
				{m: 20 * mn, active: true, since: 20 * mn, reasons: []string{ReasonCordoned}},
			},
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			fc := testingclock.NewFakeClock(t0)
			w := newWindow(fc, "", nil)
			if _, ok := w.Status(); ok {
				t.Fatal("status known before any observation")
			}
			oi := 0
			for _, c := range tc.checks {
				for oi < len(tc.obs) && tc.obs[oi].m <= c.m {
					fc.SetTime(t0.Add(tc.obs[oi].m))
					w.Observe(tc.obs[oi].at())
					oi++
				}
				fc.SetTime(t0.Add(c.m))
				st, ok := w.Status()
				if !ok {
					t.Fatalf("at +%v: status unknown", c.m)
				}
				if st.Active != c.active || !slices.Equal(st.Reasons, orEmpty(c.reasons)) {
					t.Fatalf("at +%v: %+v, want active=%v reasons=%v", c.m, st, c.active, c.reasons)
				}
				if c.active && !st.Since.Equal(t0.Add(c.since)) {
					t.Fatalf("at +%v: since +%v, want +%v", c.m, st.Since.Sub(t0), c.since)
				}
				if !c.active && !st.Since.IsZero() {
					t.Fatalf("at +%v: inactive window has since %v", c.m, st.Since)
				}
			}
		})
	}
}

func orEmpty(s []string) []string {
	if s == nil {
		return []string{}
	}
	return s
}

func TestWindowPersistsAcrossRestarts(t *testing.T) {
	dir := t.TempDir()
	fc := testingclock.NewFakeClock(t0)
	w := newWindow(fc, dir, nil)
	w.Observe(obs{m: 0, kubelet: "v1.31.4", boot: "b1", cordon: true}.at())

	// The agent restarts during the window: the window and its start survive.
	fc.SetTime(t0.Add(3 * time.Minute))
	restarted := newWindow(fc, dir, nil)
	st, ok := restarted.Status()
	if !ok || !st.Active || !st.Since.Equal(t0) || !slices.Equal(st.Reasons, []string{ReasonCordoned}) {
		t.Fatalf("restored status = %+v %v", st, ok)
	}

	// The node reboots while the agent is down: the new boot_id is compared with the saved one.
	fc.SetTime(t0.Add(time.Hour))
	restarted.Observe(obs{m: time.Hour, kubelet: "v1.31.4", boot: "b1"}.at())
	if st, _ := restarted.Status(); !st.Active {
		t.Fatalf("the uncordon seen at +1h must linger 10 minutes: %+v", st)
	}
	fc.SetTime(t0.Add(time.Hour + 10*time.Minute))
	if st, _ := restarted.Status(); st.Active {
		t.Fatalf("window still active 10 minutes after the uncordon: %+v", st)
	}
	fc.SetTime(t0.Add(2 * time.Hour))
	again := newWindow(fc, dir, nil)
	again.Observe(obs{m: 2 * time.Hour, kubelet: "v1.31.4", boot: "b2"}.at())
	if st, _ := again.Status(); !st.Active || !slices.Equal(st.Reasons, []string{ReasonBootIDChanged}) {
		t.Fatalf("reboot across a restart not detected: %+v", st)
	}

	b, err := os.ReadFile(filepath.Join(dir, StateFile)) //nolint:gosec // G304: the test's own temporary directory
	if err != nil {
		t.Fatalf("state file: %v", err)
	}
	if !bytes.Contains(b, []byte(`"node":"worker-1"`)) {
		t.Errorf("state file lacks the node: %s", b)
	}
	if _, err := os.Stat(filepath.Join(dir, StateFile+".tmp")); err == nil {
		t.Error("temporary state file left behind")
	}
}

func TestWindowIgnoresForeignOrCorruptState(t *testing.T) {
	for name, content := range map[string]string{
		"another node": `{"version":1,"node":"worker-2","last":{"bootID":"b1"},"reasons":{"cordoned":{"since":"2026-12-15T10:00:00Z"}}}`,
		"corrupt":      `{"version":1,`,
		"old version":  `{"version":0,"node":"worker-1","last":{"bootID":"b1"}}`,
	} {
		t.Run(name, func(t *testing.T) {
			dir := t.TempDir()
			if err := os.WriteFile(filepath.Join(dir, StateFile), []byte(content), 0o600); err != nil {
				t.Fatalf("write: %v", err)
			}
			w := newWindow(testingclock.NewFakeClock(t0), dir, nil)
			if _, ok := w.Status(); ok {
				t.Fatal("foreign or corrupt state was loaded")
			}
			w.Observe(obs{m: 0, boot: "b2"}.at())
			if st, _ := w.Status(); st.Active {
				t.Fatalf("a foreign baseline opened a window: %+v", st)
			}
		})
	}
}

func TestWindowUnwritableStateDir(t *testing.T) {
	file := filepath.Join(t.TempDir(), "not-a-dir")
	if err := os.WriteFile(file, nil, 0o600); err != nil {
		t.Fatalf("write: %v", err)
	}
	w := newWindow(testingclock.NewFakeClock(t0), file, nil)
	w.Observe(obs{m: 0, cordon: true}.at())
	if st, _ := w.Status(); !st.Active {
		t.Fatal("an unwritable state directory stopped the window")
	}
}

func TestWindowNotifiesAndRunExpires(t *testing.T) {
	fc := testingclock.NewFakeClock(t0)
	var changes atomic.Int32
	w := newWindow(fc, "", func() { changes.Add(1) })
	w.Observe(obs{m: 0, boot: "b1"}.at())
	if changes.Load() != 0 {
		t.Fatalf("a baseline observation notified")
	}
	w.Observe(obs{m: 0, cordon: true, boot: "b1"}.at())
	w.Observe(obs{m: 0, cordon: true, boot: "b1"}.at())
	if changes.Load() != 1 {
		t.Fatalf("changes = %d after opening, want 1", changes.Load())
	}
	fc.SetTime(t0.Add(time.Minute))
	w.Observe(obs{m: time.Minute, boot: "b1"}.at()) // uncordoned: still listed, no change
	if changes.Load() != 1 {
		t.Fatalf("uncordon inside the linger notified")
	}

	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { w.Run(ctx); close(done) }()
	waitFor(t, fc.HasWaiters)
	fc.Step(11 * time.Minute) // past the 10-minute clear
	waitFor(t, func() bool { return changes.Load() == 2 })
	if st, _ := w.Status(); st.Active {
		t.Fatalf("window still active: %+v", st)
	}
	cancel()
	<-done
}

func TestWindowFamily(t *testing.T) {
	fc := testingclock.NewFakeClock(t0)
	w := newWindow(fc, "", nil)
	if f := w.Family(); len(f.Samples) != 0 {
		t.Fatalf("samples before any observation: %+v", f.Samples)
	}
	w.Observe(obs{m: 0, cordon: true}.at())
	var buf bytes.Buffer
	if err := metrics.WriteText(&buf, []metrics.Family{w.Family()}); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	for _, want := range []string{
		`kubepulse_upgrade_window{node="worker-1",reason="cordoned"} 1`,
		`kubepulse_upgrade_window{node="worker-1",reason="kubelet-version-changed"} 0`,
		`kubepulse_upgrade_window{node="worker-1",reason="boot-id-changed"} 0`,
		`kubepulse_upgrade_window{node="worker-1",reason="static-pod-image-changed"} 0`,
	} {
		if !strings.Contains(buf.String(), want+"\n") {
			t.Errorf("exposition lacks %q:\n%s", want, buf.String())
		}
	}
}

func waitFor(t *testing.T, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatal("condition not reached within 5s")
		}
		time.Sleep(time.Millisecond)
	}
}
