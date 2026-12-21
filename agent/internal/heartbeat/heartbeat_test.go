package heartbeat

import (
	"bytes"
	"context"
	"errors"
	"io"
	"log/slog"
	"slices"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	coordinationv1 "k8s.io/api/coordination/v1"
	corev1 "k8s.io/api/core/v1"
	apierrors "k8s.io/apimachinery/pkg/api/errors"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/runtime/schema"
	"k8s.io/client-go/kubernetes/fake"
	clienttesting "k8s.io/client-go/testing"
	testingclock "k8s.io/utils/clock/testing"

	"kubepulse.example.io/agent/internal/kube/kubetest"
	"kubepulse.example.io/agent/internal/metrics"
)

const (
	ns        = "kubepulse-agent"
	node      = "worker-1"
	leaseName = "kubepulse-agent-worker-1"
)

var t0 = time.Date(2026, 12, 13, 10, 0, 0, 0, time.UTC)

func discard() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

type fixture struct {
	cs    *fake.Clientset
	clock *testingclock.FakeClock
	hb    *Heartbeat
}

func newFixture(t *testing.T, nodeErr error, objects ...runtime.Object) *fixture {
	t.Helper()
	cs := fake.NewClientset(objects...)
	fc := testingclock.NewFakeClock(t0)
	var nodes = kubetest.StaticNode(kubetest.Node(node, "uid-1", corev1.NodeSystemInfo{}), nil)
	if nodeErr != nil {
		nodes = kubetest.StaticNode(nil, nodeErr)
	}
	hb := New(Config{
		Leases: cs.CoordinationV1(), Nodes: nodes,
		Namespace: ns, Name: leaseName, NodeName: node,
		Interval: 10 * time.Second, Clock: fc, Rand: func() float64 { return 0 }, Logger: discard(),
	})
	return &fixture{cs: cs, clock: fc, hb: hb}
}

func (f *fixture) lease(t *testing.T) *coordinationv1.Lease {
	t.Helper()
	l, err := f.cs.CoordinationV1().Leases(ns).Get(context.Background(), leaseName, metav1.GetOptions{})
	if err != nil {
		t.Fatalf("get lease: %v", err)
	}
	f.cs.ClearActions() // the test's own read is not the agent's
	return l
}

func (f *fixture) actions() []string {
	out := kubetest.Actions(&f.cs.Fake)
	f.cs.ClearActions()
	return out
}

func TestRenewCreatesThenUpdates(t *testing.T) {
	f := newFixture(t, nil)
	ctx := context.Background()

	if err := f.hb.renew(ctx); err != nil {
		t.Fatalf("first renew: %v", err)
	}
	if got, want := f.actions(), []string{"get leases", "create leases"}; !slices.Equal(got, want) {
		t.Errorf("first renew actions = %v, want %v", got, want)
	}
	l := f.lease(t)
	if got := *l.Spec.HolderIdentity; got != node {
		t.Errorf("holderIdentity = %q, want %q", got, node)
	}
	if got := *l.Spec.LeaseDurationSeconds; got != 30 {
		t.Errorf("leaseDurationSeconds = %d, want 30 (3 intervals)", got)
	}
	if !l.Spec.RenewTime.Time.Equal(t0) || !l.Spec.AcquireTime.Time.Equal(t0) {
		t.Errorf("renewTime %v, acquireTime %v, want both %v", l.Spec.RenewTime, l.Spec.AcquireTime, t0)
	}
	if len(l.OwnerReferences) != 1 || l.OwnerReferences[0].Kind != "Node" || l.OwnerReferences[0].UID != "uid-1" {
		t.Errorf("ownerReferences = %+v, want the Node", l.OwnerReferences)
	}
	if l.Labels["app.kubernetes.io/name"] != "kubepulse-agent" {
		t.Errorf("labels = %v", l.Labels)
	}

	f.clock.Step(10 * time.Second)
	if err := f.hb.renew(ctx); err != nil {
		t.Fatalf("second renew: %v", err)
	}
	if got, want := f.actions(), []string{"update leases"}; !slices.Equal(got, want) {
		t.Errorf("steady-state actions = %v, want one update", got)
	}
	l = f.lease(t)
	if !l.Spec.RenewTime.Time.Equal(t0.Add(10 * time.Second)) {
		t.Errorf("renewTime = %v, want %v", l.Spec.RenewTime.Time, t0.Add(10*time.Second))
	}
	if !l.Spec.AcquireTime.Time.Equal(t0) {
		t.Errorf("acquireTime changed to %v", l.Spec.AcquireTime.Time)
	}
	if _, ok := f.hb.LastLatency(); !ok {
		t.Error("LastLatency not set after a successful renewal")
	}
}

func TestRenewAdoptsExistingLease(t *testing.T) {
	acquired := metav1.NewMicroTime(t0.Add(-time.Hour))
	old := &coordinationv1.Lease{
		ObjectMeta: metav1.ObjectMeta{Name: leaseName, Namespace: ns},
		Spec:       coordinationv1.LeaseSpec{AcquireTime: &acquired, RenewTime: &acquired},
	}
	f := newFixture(t, nil, old)
	if err := f.hb.renew(context.Background()); err != nil {
		t.Fatalf("renew: %v", err)
	}
	if got, want := f.actions(), []string{"get leases", "update leases"}; !slices.Equal(got, want) {
		t.Errorf("actions = %v, want %v", got, want)
	}
	l := f.lease(t)
	if !l.Spec.AcquireTime.Time.Equal(acquired.Time) {
		t.Errorf("acquireTime = %v, want the existing %v", l.Spec.AcquireTime.Time, acquired.Time)
	}
	if !l.Spec.RenewTime.Time.Equal(t0) {
		t.Errorf("renewTime = %v, want %v", l.Spec.RenewTime.Time, t0)
	}
}

func TestRenewRecoversFromConflictAndDeletion(t *testing.T) {
	f := newFixture(t, nil)
	ctx := context.Background()
	if err := f.hb.renew(ctx); err != nil {
		t.Fatalf("renew: %v", err)
	}
	f.actions()

	// Someone else updated the Lease: the cached copy conflicts once.
	var conflicted atomic.Bool
	f.cs.PrependReactor("update", "leases", func(clienttesting.Action) (bool, runtime.Object, error) {
		if conflicted.CompareAndSwap(false, true) {
			return true, nil, apierrors.NewConflict(schema.GroupResource{Resource: "leases"}, leaseName, errors.New("stale"))
		}
		return false, nil, nil
	})
	if err := f.hb.renew(ctx); err != nil {
		t.Fatalf("renew after conflict: %v", err)
	}
	if got, want := f.actions(), []string{"update leases", "get leases", "update leases"}; !slices.Equal(got, want) {
		t.Errorf("conflict actions = %v, want %v", got, want)
	}

	// The Lease was deleted: update and get say NotFound, so it is created again.
	if err := f.cs.CoordinationV1().Leases(ns).Delete(ctx, leaseName, metav1.DeleteOptions{}); err != nil {
		t.Fatalf("delete: %v", err)
	}
	f.actions()
	if err := f.hb.renew(ctx); err != nil {
		t.Fatalf("renew after deletion: %v", err)
	}
	if got, want := f.actions(), []string{"update leases", "get leases", "create leases"}; !slices.Equal(got, want) {
		t.Errorf("deletion actions = %v, want %v", got, want)
	}
}

func TestRenewWithoutNodeCreatesLeaseWithoutOwner(t *testing.T) {
	f := newFixture(t, errors.New("forbidden"))
	if err := f.hb.renew(context.Background()); err != nil {
		t.Fatalf("renew: %v", err)
	}
	if refs := f.lease(t).OwnerReferences; len(refs) != 0 {
		t.Errorf("ownerReferences = %+v, want none", refs)
	}
}

func TestRunBacksOffAndCountsFailures(t *testing.T) {
	f := newFixture(t, nil)
	var failing atomic.Bool
	failing.Store(true)
	var attempts atomic.Int32
	f.cs.PrependReactor("*", "leases", func(clienttesting.Action) (bool, runtime.Object, error) {
		attempts.Add(1)
		if failing.Load() {
			return true, nil, errors.New("connection refused")
		}
		return false, nil, nil
	})

	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { f.hb.Run(ctx); close(done) }()
	defer func() { cancel(); <-done }()

	select {
	case <-f.hb.FirstAttempt():
	case <-time.After(5 * time.Second):
		t.Fatal("FirstAttempt not closed after a failed first renewal")
	}
	waitFor(t, func() bool { return f.clock.HasWaiters() })
	if got := f.hb.Failures(); got != 1 {
		t.Fatalf("failures = %d, want 1", got)
	}

	// Backoff: 1 s, 2 s, 4 s, 8 s, then capped at the 10 s interval.
	for i, wait := range []time.Duration{time.Second, 2 * time.Second, 4 * time.Second, 8 * time.Second, 10 * time.Second} {
		wantFailures := uint64(2) + uint64(i) // #nosec G115 -- i is a small non-negative loop index
		before := attempts.Load()
		f.clock.Step(wait - time.Millisecond)
		if attempts.Load() != before {
			t.Fatalf("retry %d came before %v", i+1, wait)
		}
		f.clock.Step(time.Millisecond)
		waitFor(t, func() bool { return f.hb.Failures() == wantFailures && f.clock.HasWaiters() })
	}

	// Recovery: the next attempt succeeds and the wait returns to the interval.
	failing.Store(false)
	f.clock.Step(10 * time.Second)
	waitFor(t, func() bool { return f.hb.lastSuccess.Load() != 0 && f.clock.HasWaiters() })
	before := attempts.Load()
	f.clock.Step(10*time.Second - time.Millisecond)
	if attempts.Load() != before {
		t.Fatal("renewal after recovery came before the interval")
	}
	f.clock.Step(time.Millisecond)
	waitFor(t, func() bool { return attempts.Load() > before })

	var b bytes.Buffer
	if err := metrics.WriteText(&b, []metrics.Family{f.hb.Family(node)}); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	if want := `kubepulse_agent_heartbeat_failures_total{node="worker-1"} 6`; !strings.Contains(b.String(), want) {
		t.Errorf("exposition lacks %q:\n%s", want, b.String())
	}
}

// TestEffectiveIntervalIsAnnouncedBeforeItApplies follows a large-cluster interval change: each
// renewal writes the interval it then waits (annotation and leaseDurationSeconds), so the Lease
// never promises a shorter silence threshold than the agent keeps.
func TestEffectiveIntervalIsAnnouncedBeforeItApplies(t *testing.T) {
	f := newFixture(t, nil)
	var effective atomic.Int64
	effective.Store(int64(10 * time.Second))
	f.hb.cfg.Effective = func() time.Duration { return time.Duration(effective.Load()) }
	var renewals atomic.Int32
	f.cs.PrependReactor("*", "leases", func(a clienttesting.Action) (bool, runtime.Object, error) {
		if a.GetVerb() == "create" || a.GetVerb() == "update" {
			renewals.Add(1)
		}
		return false, nil, nil
	})
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { f.hb.Run(ctx); close(done) }()
	defer func() { cancel(); <-done }()

	check := func(step string, wantRenewals int32, wantSeconds string, wantDuration int32) {
		t.Helper()
		waitFor(t, func() bool { return renewals.Load() == wantRenewals && f.clock.HasWaiters() })
		l := f.lease(t)
		if got := l.Annotations[IntervalAnnotation]; got != wantSeconds {
			t.Errorf("%s: annotation %s = %q, want %q", step, IntervalAnnotation, got, wantSeconds)
		}
		if got := *l.Spec.LeaseDurationSeconds; got != wantDuration {
			t.Errorf("%s: leaseDurationSeconds = %d, want %d", step, got, wantDuration)
		}
	}
	stepExactly := func(step string, d time.Duration) {
		t.Helper()
		before := renewals.Load()
		f.clock.Step(d - time.Millisecond)
		if renewals.Load() != before {
			t.Fatalf("%s: renewal before %v", step, d)
		}
		f.clock.Step(time.Millisecond)
	}

	check("first renewal", 1, "10", 30)
	// The cluster grows: the wait already running keeps the announced 10 s; the next renewal
	// announces 50 s before waiting it.
	effective.Store(int64(50 * time.Second))
	stepExactly("old interval", 10*time.Second)
	check("grown", 2, "50", 150)
	// The cluster shrinks: the 50 s wait runs out, then 20 s applies.
	effective.Store(int64(20 * time.Second))
	stepExactly("announced 50 s", 50*time.Second)
	check("shrunk", 3, "20", 60)
	stepExactly("announced 20 s", 20*time.Second)
	check("steady", 4, "20", 60)
	// A non-positive effective interval falls back to the configured one.
	effective.Store(0)
	stepExactly("announced 20 s again", 20*time.Second)
	check("fallback", 5, "10", 30)
}

func TestTimings(t *testing.T) {
	h := New(Config{Leases: fake.NewClientset().CoordinationV1(), Interval: 10 * time.Second, Rand: func() float64 { return 1 }})
	if got, want := h.jitter(10*time.Second), 9*time.Second; got != want {
		t.Errorf("jitter at the top of the range = %v, want %v", got, want)
	}
	if got, want := h.backoff(20, 10*time.Second), 9*time.Second; got != want {
		t.Errorf("backoff after many failures = %v, want the jittered interval %v", got, want)
	}
	for _, tc := range []struct {
		interval    time.Duration
		wantTimeout time.Duration
		wantLease   int32
	}{
		{time.Second, time.Second, 3},
		{10 * time.Second, 10 * time.Second, 30},
		{300 * time.Second, 10 * time.Second, 900},
		{500 * time.Millisecond, time.Second, 2},
	} {
		if got := requestTimeout(tc.interval); got != tc.wantTimeout {
			t.Errorf("requestTimeout(%v) = %v, want %v", tc.interval, got, tc.wantTimeout)
		}
		if got := leaseDurationSeconds(tc.interval); got != tc.wantLease {
			t.Errorf("leaseDurationSeconds(%v) = %d, want %d", tc.interval, got, tc.wantLease)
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
