package report

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/apis/meta/v1/unstructured"
	testingclock "k8s.io/utils/clock/testing"

	"kubepulse.example.io/agent/internal/kube"
	"kubepulse.example.io/agent/internal/kube/kubetest"
)

var t0 = time.Date(2026, 12, 13, 10, 0, 0, 0, time.UTC)

// recorder is a Writer that keeps every status written.
type recorder struct {
	mu     sync.Mutex
	writes []map[string]any
	err    error
}

func (r *recorder) Write(_ context.Context, status map[string]any) error {
	r.mu.Lock()
	defer r.mu.Unlock()
	if r.err != nil {
		return r.err
	}
	r.writes = append(r.writes, status)
	return nil
}

func (r *recorder) count() int {
	r.mu.Lock()
	defer r.mu.Unlock()
	return len(r.writes)
}

func (r *recorder) last() map[string]any {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.writes[len(r.writes)-1]
}

// inputs are mutable test inputs.
type inputs struct {
	mu       sync.Mutex
	latency  time.Duration
	cross    *float64
	window   *UpgradeWindow
	factsOK  bool
	factsWhy string
}

func (in *inputs) toInputs() Inputs {
	return Inputs{
		APIServerLatency: func() (time.Duration, bool) {
			in.mu.Lock()
			defer in.mu.Unlock()
			return in.latency, true
		},
		Probes: func() *Probes {
			in.mu.Lock()
			defer in.mu.Unlock()
			if in.cross == nil {
				return nil
			}
			v := *in.cross
			return &Probes{CrossNodeSuccess: &v}
		},
		Window: func() *UpgradeWindow {
			in.mu.Lock()
			defer in.mu.Unlock()
			return in.window
		},
		Conditions: func() []ConditionInput {
			in.mu.Lock()
			defer in.mu.Unlock()
			status := "False"
			if in.factsOK {
				status = "True"
			}
			return []ConditionInput{{Type: "FactsPublished", Status: status, Reason: in.factsWhy}}
		},
	}
}

func (in *inputs) set(f func(*inputs)) {
	in.mu.Lock()
	defer in.mu.Unlock()
	f(in)
}

func newReporter(w Writer, in *inputs, fc *testingclock.FakeClock) *Reporter {
	return New(Config{
		Writer: w, AgentVersion: "0.3.0", MaxAge: 60 * time.Second, CheckInterval: 10 * time.Second,
		Inputs: in.toInputs(), Clock: fc, Logger: slog.New(slog.NewTextHandler(io.Discard, nil)),
	})
}

func f64(v float64) *float64 { return &v }

func TestReportWritesOnChangeAndMaxAge(t *testing.T) {
	fc := testingclock.NewFakeClock(t0)
	w := &recorder{}
	in := &inputs{latency: 12 * time.Millisecond, cross: f64(1), factsOK: true, factsWhy: "Published"}
	r := newReporter(w, in, fc)
	ctx := context.Background()

	steps := []struct {
		name      string
		advance   time.Duration
		change    func(*inputs)
		wantWrite bool
	}{
		{name: "first report", wantWrite: true},
		{name: "nothing changed", advance: 10 * time.Second},
		{name: "latency is not significant", advance: 10 * time.Second, change: func(i *inputs) { i.latency = 80 * time.Millisecond }},
		{name: "small ratio move", advance: 10 * time.Second, change: func(i *inputs) { i.cross = f64(0.85) }},
		{name: "max age refresh", advance: 30 * time.Second, wantWrite: true},
		{name: "drift below the threshold vs the last write", advance: 10 * time.Second, change: func(i *inputs) { i.cross = f64(0.7) }},
		{name: "drift past the threshold vs the last write", advance: 10 * time.Second, change: func(i *inputs) { i.cross = f64(0.6) }, wantWrite: true},
		{name: "window opens within the minimum gap", advance: 5 * time.Second, change: func(i *inputs) {
			i.window = &UpgradeWindow{Active: true, Since: "2026-12-13T10:01:35Z", Reasons: []string{"cordoned", "kubelet-version-changed"}}
		}},
		{name: "window change after the gap", advance: 5 * time.Second, wantWrite: true},
		{name: "same reasons in another order", advance: 10 * time.Second, change: func(i *inputs) {
			i.window = &UpgradeWindow{Active: true, Since: "2026-12-13T10:01:35Z", Reasons: []string{"kubelet-version-changed", "cordoned"}}
		}},
		{name: "probe disappears", advance: 10 * time.Second, change: func(i *inputs) { i.cross = nil }, wantWrite: true},
		{name: "facts condition flips", advance: 10 * time.Second, change: func(i *inputs) { i.factsOK, i.factsWhy = false, "PublishFailed" }, wantWrite: true},
	}
	for _, s := range steps {
		fc.Step(s.advance)
		if s.change != nil {
			in.set(s.change)
		}
		before := w.count()
		wrote, err := r.step(ctx)
		if err != nil {
			t.Fatalf("%s: %v", s.name, err)
		}
		if wrote != s.wantWrite || (w.count() > before) != s.wantWrite {
			t.Fatalf("%s: wrote = %v, want %v", s.name, wrote, s.wantWrite)
		}
	}

	last := w.last()
	if last["agentVersion"] != "0.3.0" || last["reportedAt"] != "2026-12-13T10:02:00Z" {
		t.Errorf("header = %v %v", last["agentVersion"], last["reportedAt"])
	}
	if ms, _, _ := unstructured.NestedInt64(last, "probes", "apiServerLatencyMs"); ms != 80 {
		t.Errorf("apiServerLatencyMs = %d, want 80", ms)
	}
	if _, found, _ := unstructured.NestedFieldNoCopy(last, "probes", "crossNodeSuccess"); found {
		t.Error("crossNodeSuccess still reported after the probe disappeared")
	}
	conds, _, _ := unstructured.NestedSlice(last, "conditions")
	if len(conds) != 2 {
		t.Fatalf("conditions = %v", conds)
	}
	reporting, _ := conds[0].(map[string]any)
	factsCond, _ := conds[1].(map[string]any)
	if reporting["type"] != "Reporting" || reporting["status"] != "True" || reporting["lastTransitionTime"] != "2026-12-13T10:00:00Z" {
		t.Errorf("Reporting = %v, want True since the first report", reporting)
	}
	if factsCond["status"] != "False" || factsCond["reason"] != "PublishFailed" || factsCond["lastTransitionTime"] != "2026-12-13T10:02:00Z" {
		t.Errorf("FactsPublished = %v, want False since the flip", factsCond)
	}
	if _, found := last["logTemplates"]; found {
		t.Error("logTemplates written without a source")
	}
}

// TestReportFollowsScaledIntervals runs the same rule with large-cluster intervals (a 50 s
// heartbeat and a 300 s max age, as at 5,000 nodes): a quiet node writes once per max age, and a
// significant change waits out the scaled minimum gap.
func TestReportFollowsScaledIntervals(t *testing.T) {
	fc := testingclock.NewFakeClock(t0)
	w := &recorder{}
	in := &inputs{cross: f64(1), factsOK: true, factsWhy: "Published"}
	var mu sync.Mutex
	check, maxAge := 50*time.Second, 300*time.Second
	r := New(Config{
		Writer: w, AgentVersion: "0.3.0", MaxAge: 60 * time.Second, CheckInterval: 10 * time.Second,
		Intervals: func() (time.Duration, time.Duration) {
			mu.Lock()
			defer mu.Unlock()
			return check, maxAge
		},
		Inputs: in.toInputs(), Clock: fc, Logger: slog.New(slog.NewTextHandler(io.Discard, nil)),
	})
	ctx := context.Background()
	steps := []struct {
		name      string
		advance   time.Duration
		change    func(*inputs)
		wantWrite bool
	}{
		{name: "first report", wantWrite: true},
		{name: "past the configured max age, not the scaled one", advance: 250 * time.Second},
		{name: "scaled max age", advance: 50 * time.Second, wantWrite: true},
		{name: "significant change inside the scaled gap", advance: 40 * time.Second, change: func(i *inputs) { i.cross = f64(0.3) }},
		{name: "after the scaled gap", advance: 10 * time.Second, wantWrite: true},
		{name: "quiet again", advance: 299 * time.Second},
		{name: "max age", advance: time.Second, wantWrite: true},
	}
	for _, s := range steps {
		fc.Step(s.advance)
		if s.change != nil {
			in.set(s.change)
		}
		wrote, err := r.step(ctx)
		if err != nil {
			t.Fatalf("%s: %v", s.name, err)
		}
		if wrote != s.wantWrite {
			t.Fatalf("%s: wrote = %v, want %v", s.name, wrote, s.wantWrite)
		}
	}
	// Non-positive effective values fall back to the configured ones.
	mu.Lock()
	check, maxAge = 0, 0
	mu.Unlock()
	if c, m := r.intervals(); c != 10*time.Second || m != 60*time.Second {
		t.Errorf("fallback intervals = %v, %v; want 10s, 1m0s", c, m)
	}
}

func TestReportRetriesFailedWrite(t *testing.T) {
	fc := testingclock.NewFakeClock(t0)
	w := &recorder{err: errors.New("apiserver unavailable")}
	r := newReporter(w, &inputs{factsOK: true}, fc)
	if _, err := r.step(context.Background()); err == nil {
		t.Fatal("step succeeded although the write failed")
	}
	w.err = nil
	fc.Step(time.Second)
	if wrote, err := r.step(context.Background()); err != nil || !wrote {
		t.Fatalf("retry: wrote %v, err %v; want a write", wrote, err)
	}
}

func TestRunTriggerAndShutdown(t *testing.T) {
	fc := testingclock.NewFakeClock(t0)
	w := &recorder{}
	in := &inputs{cross: f64(1), factsOK: true}
	r := newReporter(w, in, fc)
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { r.Run(ctx); close(done) }()

	waitFor(t, func() bool { return w.count() == 1 && fc.HasWaiters() })
	fc.Step(10 * time.Second) // a check with no change
	waitFor(t, fc.HasWaiters)
	fc.Step(2 * time.Second)
	in.set(func(i *inputs) { i.cross = f64(0.1) })
	r.Trigger()
	waitFor(t, func() bool { return w.count() == 2 })

	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not stop")
	}
}

func TestReportThroughStatusWriter(t *testing.T) {
	dyn := kubetest.NewDynamic()
	nodes := kubetest.StaticNode(kubetest.Node("worker-1", "uid-1", corev1.NodeSystemInfo{}), nil)
	sw := kube.NewStatusWriter(dyn, kube.NodeReportResource, "NodeReport", "worker-1", nil, nodes)
	r := newReporter(sw, &inputs{factsOK: true, factsWhy: "Published"}, testingclock.NewFakeClock(t0))
	if _, err := r.step(context.Background()); err != nil {
		t.Fatalf("step: %v", err)
	}
	obj, err := dyn.Resource(kube.NodeReportResource).Get(context.Background(), "worker-1", metav1.GetOptions{})
	if err != nil {
		t.Fatalf("get NodeReport: %v", err)
	}
	if v, _, _ := unstructured.NestedString(obj.Object, "status", "agentVersion"); v != "0.3.0" {
		t.Errorf("status.agentVersion = %q", v)
	}
	if refs := obj.GetOwnerReferences(); len(refs) != 1 || refs[0].Name != "worker-1" {
		t.Errorf("ownerReferences = %+v", refs)
	}
}

func TestSignificant(t *testing.T) {
	base := func() *Status {
		return &Status{AgentVersion: "1", Probes: &Probes{DNSSuccess: f64(1)}, Conditions: []Condition{{Type: "Reporting", Status: "True"}}}
	}
	if _, ok := significant(base(), base()); ok {
		t.Error("identical reports are significant")
	}
	exactly := base()
	exactly.Probes.DNSSuccess = f64(0.8)
	if _, ok := significant(base(), exactly); ok {
		t.Error("a move of exactly 0.2 is significant; the spec says more than 0.2")
	}
	closed := base()
	closed.UpgradeWindow = &UpgradeWindow{Active: false}
	if why, ok := significant(base(), closed); !ok || why != "upgrade window" {
		t.Errorf("window appearing: %q %v", why, ok)
	}
}

func TestSignificantProbesAndWindow(t *testing.T) {
	active := func(reasons ...string) *UpgradeWindow {
		return &UpgradeWindow{Active: true, Since: "2026-12-15T10:00:00Z", Reasons: reasons}
	}
	probes := func(cross, dns, large *float64) *Probes {
		return &Probes{CrossNodeSuccess: cross, DNSSuccess: dns, LargePayloadSuccess: large}
	}
	tests := []struct {
		name    string
		prev    *Status
		cur     *Status
		want    bool
		wantWhy string
	}{
		{name: "window opens", prev: &Status{}, cur: &Status{UpgradeWindow: active("cordoned")}, want: true, wantWhy: "upgrade window"},
		{name: "window clears", prev: &Status{UpgradeWindow: active("cordoned")}, cur: &Status{UpgradeWindow: &UpgradeWindow{Reasons: []string{}}}, want: true, wantWhy: "upgrade window"},
		{name: "reason added", prev: &Status{UpgradeWindow: active("cordoned")}, cur: &Status{UpgradeWindow: active("cordoned", "kubelet-version-changed")}, want: true, wantWhy: "upgrade window"},
		{name: "same window", prev: &Status{UpgradeWindow: active("cordoned")}, cur: &Status{UpgradeWindow: active("cordoned")}},
		{name: "dns drops by 0.5", prev: &Status{Probes: probes(f64(1), f64(1), f64(1))}, cur: &Status{Probes: probes(f64(1), f64(0.5), f64(1))}, want: true, wantWhy: "probe dnsSuccess"},
		{name: "large payload appears", prev: &Status{Probes: probes(f64(1), f64(1), nil)}, cur: &Status{Probes: probes(f64(1), f64(1), f64(1))}, want: true, wantWhy: "probe largePayloadSuccess"},
		{name: "cross-node drops by 0.25 (S1)", prev: &Status{Probes: probes(f64(1), nil, nil)}, cur: &Status{Probes: probes(f64(0.75), nil, nil)}, want: true, wantWhy: "probe crossNodeSuccess"},
		{name: "probes section appears with only latency", prev: &Status{}, cur: &Status{Probes: &Probes{APIServerLatencyMs: new(int64)}}},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			why, got := significant(tc.prev, tc.cur)
			if got != tc.want || (tc.want && why != tc.wantWhy) {
				t.Errorf("significant = %q %v, want %q %v", why, got, tc.wantWhy, tc.want)
			}
		})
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

// TestCanaryPeersConditionIsSignificant covers the masking bug: with the peer list undelivered,
// the report says so at once, and carries no crossNodeSuccess to read as healthy.
func TestCanaryPeersConditionIsSignificant(t *testing.T) {
	fc := testingclock.NewFakeClock(t0)
	w := &recorder{}
	var mu sync.Mutex
	cond := ConditionInput{Type: "CanaryPeers", Status: "True", Reason: "Delivered", Message: "ok"}
	cross := f64(1)
	r := New(Config{
		Writer: w, AgentVersion: "0.3.0", MaxAge: 60 * time.Second, CheckInterval: 10 * time.Second,
		Inputs: Inputs{
			Probes: func() *Probes {
				mu.Lock()
				defer mu.Unlock()
				if cross == nil {
					return &Probes{DNSSuccess: f64(1)} // the pod path has no data
				}
				return &Probes{CrossNodeSuccess: cross, DNSSuccess: f64(1)}
			},
			Conditions: func() []ConditionInput { mu.Lock(); defer mu.Unlock(); return []ConditionInput{cond} },
		},
		Clock: fc, Logger: slog.New(slog.NewTextHandler(io.Discard, nil)),
	})
	ctx := context.Background()
	step := func(want bool, name string) {
		t.Helper()
		wrote, err := r.step(ctx)
		if err != nil || wrote != want {
			t.Fatalf("%s: wrote=%v err=%v, want wrote=%v", name, wrote, err, want)
		}
	}
	step(true, "first report")
	fc.Step(10 * time.Second)
	mu.Lock()
	cond.Message = "different words"
	mu.Unlock()
	step(false, "a changed message alone")
	fc.Step(10 * time.Second)
	mu.Lock()
	cond = ConditionInput{Type: "CanaryPeers", Status: "False", Reason: "Forbidden", Message: "hint"}
	cross = nil
	mu.Unlock()
	step(true, "peers no longer delivered")
	st := w.last()
	probes, _ := st["probes"].(map[string]any)
	if _, ok := probes["crossNodeSuccess"]; ok {
		t.Errorf("crossNodeSuccess reported while the pod path has no data: %v", probes)
	}
	var found bool
	conds, _ := st["conditions"].([]any)
	for _, c := range conds {
		if m, _ := c.(map[string]any); m["type"] == "CanaryPeers" && m["status"] == "False" && m["reason"] == "Forbidden" {
			found = true
		}
	}
	if !found {
		t.Errorf("no CanaryPeers False/Forbidden condition in %v", st["conditions"])
	}
	if why, ok := significant(&Status{Conditions: []Condition{{Type: "CanaryPeers", Status: "True", Reason: "Delivered"}}},
		&Status{Conditions: []Condition{{Type: "CanaryPeers", Status: "False", Reason: "Forbidden"}}}); !ok || why != "condition CanaryPeers" {
		t.Errorf("significant = %q %v", why, ok)
	}
}

func TestLogTemplatesSectionIsCapped(t *testing.T) {
	tpl := make([]LogTemplate, 80)
	for i := range tpl {
		tpl[i] = LogTemplate{ID: "id", Namespace: "ns", Container: "c", Level: "info", Text: "x", FirstSeen: "2026-12-13T10:00:00Z"}
	}
	long := make([]rune, 2000)
	for i := range long {
		long[i] = 'a'
	}
	tpl[0].Text = string(long)
	in := &LogTemplates{NewTemplates5m: 80, Templates: tpl}
	got := capLogTemplates(in)
	if len(got.Templates) != MaxLogTemplates || got.NewTemplates5m != 80 {
		t.Fatalf("%d templates, newTemplates5m %d", len(got.Templates), got.NewTemplates5m)
	}
	if n := len([]rune(got.Templates[0].Text)); n != MaxLogTemplateText {
		t.Errorf("text is %d characters, want %d", n, MaxLogTemplateText)
	}
	if len(in.Templates) != 80 || len([]rune(in.Templates[0].Text)) != 2000 {
		t.Error("the input was modified")
	}
	if capLogTemplates(nil) != nil {
		t.Error("nil must stay nil")
	}
}

func TestLogRestartsAreCapped(t *testing.T) {
	line := LogLine{Level: "error", Text: strings.Repeat("ö", 400)}
	in := &LogTemplates{BeforeRestart: make([]LogRestart, 30)}
	for i := range in.BeforeRestart {
		in.BeforeRestart[i] = LogRestart{Namespace: "ns", Pod: "p", Container: "c", Lines: []LogLine{line, line, line, line, line}}
	}
	got := capLogTemplates(in)
	if len(got.BeforeRestart) != MaxLogRestarts || len(got.BeforeRestart[0].Lines) != MaxLogRestartLines {
		t.Fatalf("%d restarts with %d lines", len(got.BeforeRestart), len(got.BeforeRestart[0].Lines))
	}
	if n := len([]rune(got.BeforeRestart[0].Lines[0].Text)); n != MaxLogRestartText {
		t.Errorf("text is %d characters, want %d", n, MaxLogRestartText)
	}
	if len([]rune(in.BeforeRestart[0].Lines[0].Text)) != 400 || len(in.BeforeRestart[0].Lines) != 5 {
		t.Error("the source was changed")
	}
}

func TestLogTemplatesRideAlongWithoutBeingSignificant(t *testing.T) {
	prev := &Status{LogTemplates: &LogTemplates{NewTemplates5m: 0}}
	cur := &Status{LogTemplates: &LogTemplates{NewTemplates5m: 40, ErrorRate5m: 0.9, Templates: []LogTemplate{{ID: "a"}}}}
	if why, changed := significant(prev, cur); changed {
		t.Errorf("log templates alone are significant: %s", why)
	}
}
