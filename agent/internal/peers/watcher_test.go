package peers

import (
	"context"
	"fmt"
	"io"
	"log/slog"
	"net/netip"
	"slices"
	"sync/atomic"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/labels"
	"k8s.io/client-go/kubernetes/fake"
)

const ns = "kubepulse-agent"

var canaryLabels = map[string]string{"app.kubernetes.io/name": "kubepulse", "app.kubernetes.io/component": "canary"}

func discard() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

func selector(t *testing.T) labels.Selector {
	t.Helper()
	sel, err := labels.Parse("app.kubernetes.io/name=kubepulse,app.kubernetes.io/component=canary")
	if err != nil {
		t.Fatalf("selector: %v", err)
	}
	return sel
}

type podOpt func(*corev1.Pod)

func pod(name, node, ip string, opts ...podOpt) *corev1.Pod {
	p := &corev1.Pod{
		ObjectMeta: metav1.ObjectMeta{
			Name: name, Namespace: ns, Labels: canaryLabels,
			CreationTimestamp: metav1.NewTime(time.Date(2026, 12, 15, 10, 0, 0, 0, time.UTC)),
		},
		Spec: corev1.PodSpec{NodeName: node, Containers: []corev1.Container{{Name: "canary", Image: "kubepulse-canary"}}},
		Status: corev1.PodStatus{
			Phase: corev1.PodRunning, PodIP: ip,
			Conditions: []corev1.PodCondition{
				{Type: corev1.PodScheduled, Status: corev1.ConditionTrue},
				{Type: corev1.PodReady, Status: corev1.ConditionTrue},
			},
		},
	}
	for _, o := range opts {
		o(p)
	}
	return p
}

func notReady(p *corev1.Pod) { p.Status.Conditions[1].Status = corev1.ConditionFalse }
func pending(p *corev1.Pod)  { p.Status.Phase = corev1.PodPending }
func deleting(p *corev1.Pod) { now := metav1.Now(); p.DeletionTimestamp = &now }
func otherApp(p *corev1.Pod) { p.Labels = map[string]string{"app": "other"} }
func createdAt(m int) podOpt {
	return func(p *corev1.Pod) {
		p.CreationTimestamp.Time = p.CreationTimestamp.Add(time.Duration(m) * time.Minute)
	}
}
func addrs(s ...string) []netip.Addr {
	out := make([]netip.Addr, len(s))
	for i, a := range s {
		out[i] = netip.MustParseAddr(a)
	}
	return out
}

func TestCompute(t *testing.T) {
	sel := selector(t)
	pods := []*corev1.Pod{
		pod("c-self-old", "worker-1", "10.244.1.4", deleting),
		pod("c-self", "worker-1", "10.244.1.5", notReady), // local needs no Ready condition
		pod("c-2", "worker-2", "10.244.2.7"),
		pod("c-3", "worker-3", "10.244.10.3"),
		pod("c-4", "worker-4", "fd00::4"),
		pod("c-5-not-ready", "worker-5", "10.244.5.5", notReady),
		pod("c-6-pending", "worker-6", "10.244.6.6", pending),
		pod("c-7-deleting", "worker-7", "10.244.7.7", deleting),
		pod("c-8-no-ip", "worker-8", ""),
		pod("c-9-loopback", "worker-9", "127.0.0.1"),
		pod("c-10-zoned", "worker-10", "fe80::1%eth0"),
		pod("c-11-garbage", "worker-11", "not-an-ip"),
		pod("c-12-other-app", "worker-12", "10.244.12.12", otherApp),
		pod("c-13-duplicate-ip", "worker-13", "10.244.2.7"),
		pod("c-14-mapped", "worker-14", "::ffff:10.244.14.14"),
		pod("c-15-same-as-local", "worker-15", "10.244.1.5"),
	}
	got := Compute(pods, "worker-1", sel, MaxPeers)
	want := Snapshot{
		Synced: true, Local: netip.MustParseAddr("10.244.1.5"),
		Remote: addrs("10.244.2.7", "10.244.10.3", "10.244.14.14", "fd00::4"), RemoteTotal: 4,
	}
	if !got.equal(want) {
		t.Fatalf("Compute =\n  %+v\nwant\n  %+v", got, want)
	}

	// During a rollout two local canaries may coexist: the newest one wins.
	two := []*corev1.Pod{pod("c-a", "worker-1", "10.244.1.8"), pod("c-b", "worker-1", "10.244.1.9", createdAt(5))}
	if got := Compute(two, "worker-1", sel, MaxPeers).Local; got != netip.MustParseAddr("10.244.1.9") {
		t.Errorf("local = %v, want the newest pod's 10.244.1.9", got)
	}
	if got := Compute(nil, "worker-1", sel, MaxPeers); !got.Synced || got.Local.IsValid() || len(got.Remote) != 0 {
		t.Errorf("Compute(nil) = %+v", got)
	}
}

func TestComputeCapsAtMaxPeers(t *testing.T) {
	sel := selector(t)
	const n = 6000
	pods := make([]*corev1.Pod, 0, n+1)
	pods = append(pods, pod("c-self", "worker-1", "10.0.0.1"))
	for i := range n {
		pods = append(pods, pod(fmt.Sprintf("c-%d", i), fmt.Sprintf("node-%d", i), fmt.Sprintf("10.1.%d.%d", i/200, i%200+1)))
	}
	a := Compute(pods, "worker-1", sel, MaxPeers)
	if len(a.Remote) != MaxPeers || a.RemoteTotal != n {
		t.Fatalf("remote %d of %d, want %d of %d", len(a.Remote), a.RemoteTotal, MaxPeers, n)
	}
	if !slices.IsSortedFunc(a.Remote, func(x, y netip.Addr) int { return x.Compare(y) }) {
		t.Error("capped list is not sorted")
	}
	if again := Compute(pods, "worker-1", sel, MaxPeers); !slices.Equal(again.Remote, a.Remote) {
		t.Error("the capped subset is not stable between computations")
	}
	// Another node keeps a different subset, so together the nodes cover more peers.
	b := Compute(pods, "worker-2", sel, MaxPeers)
	union := map[netip.Addr]bool{}
	for _, ip := range slices.Concat(a.Remote, b.Remote) {
		union[ip] = true
	}
	if len(union) <= MaxPeers {
		t.Errorf("two nodes cover %d peers, want more than %d", len(union), MaxPeers)
	}
}

func TestTrimPod(t *testing.T) {
	p := pod("c-2", "worker-2", "10.244.2.7")
	p.Annotations = map[string]string{"big": "value"}
	out, err := trimPod(p)
	if err != nil {
		t.Fatalf("trimPod: %v", err)
	}
	got, ok := out.(*corev1.Pod)
	if !ok {
		t.Fatalf("trimPod returned %T", out)
	}
	if len(got.Spec.Containers) != 0 || got.Annotations != nil || len(got.Status.Conditions) != 1 {
		t.Errorf("trimmed pod keeps unneeded fields: %+v", got)
	}
	if got.Spec.NodeName != "worker-2" || got.Status.PodIP != "10.244.2.7" || !ready(got) || got.Labels == nil {
		t.Errorf("trimmed pod lost needed fields: %+v", got)
	}
	if tomb, _ := trimPod("tombstone"); tomb != "tombstone" {
		t.Error("non-pod objects must pass through")
	}
}

func TestWatcherFollowsCanaryPods(t *testing.T) {
	cs := fake.NewClientset(
		pod("c-self", "worker-1", "10.244.1.5"),
		pod("c-2", "worker-2", "10.244.2.7"),
		pod("unrelated", "worker-2", "10.244.2.99", otherApp),
	)
	var changes atomic.Int32
	w := NewWatcher(WatcherConfig{
		Pods: cs.CoreV1(), Namespace: ns, Selector: selector(t), NodeName: "worker-1",
		OnChange: func() { changes.Add(1) }, Debounce: -1, Logger: discard(),
	})
	if w.Snapshot().Synced {
		t.Fatal("synced before Run")
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { w.Run(ctx); close(done) }()

	waitFor(t, "initial sync", func() bool { return w.Snapshot().Synced })
	snap := w.Snapshot()
	if snap.Local != netip.MustParseAddr("10.244.1.5") || !slices.Equal(snap.Remote, addrs("10.244.2.7")) {
		t.Fatalf("snapshot = %+v", snap)
	}
	// The snapshot is stored just before OnChange runs, so wait for the call.
	waitFor(t, "OnChange after the initial sync", func() bool { return changes.Load() == 1 })

	pods := cs.CoreV1().Pods(ns)
	if _, err := pods.Create(ctx, pod("c-3", "worker-3", "10.244.3.9"), metav1.CreateOptions{}); err != nil {
		t.Fatalf("create: %v", err)
	}
	waitFor(t, "new canary", func() bool { return len(w.Snapshot().Remote) == 2 })
	if err := pods.Delete(ctx, "c-2", metav1.DeleteOptions{}); err != nil {
		t.Fatalf("delete: %v", err)
	}
	waitFor(t, "deleted canary", func() bool { return slices.Equal(w.Snapshot().Remote, addrs("10.244.3.9")) })
	before := changes.Load()
	// A status change that does not alter the snapshot calls nothing.
	p, err := pods.Get(ctx, "c-3", metav1.GetOptions{})
	if err != nil {
		t.Fatalf("get: %v", err)
	}
	p.Status.HostIP = "10.0.0.3"
	if _, err := pods.UpdateStatus(ctx, p, metav1.UpdateOptions{}); err != nil {
		t.Fatalf("update: %v", err)
	}
	time.Sleep(50 * time.Millisecond)
	if changes.Load() != before {
		t.Errorf("an irrelevant update called OnChange")
	}

	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not stop")
	}
}

func waitFor(t *testing.T, what string, cond func() bool) {
	t.Helper()
	deadline := time.Now().Add(5 * time.Second)
	for !cond() {
		if time.Now().After(deadline) {
			t.Fatalf("%s: not reached within 5s", what)
		}
		time.Sleep(time.Millisecond)
	}
}
