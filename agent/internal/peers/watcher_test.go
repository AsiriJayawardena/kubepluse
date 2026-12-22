package peers

import (
	"context"
	"fmt"
	"io"
	"log/slog"
	"net/netip"
	"slices"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/labels"
	"k8s.io/client-go/kubernetes/fake"

	"kubepulse.example.io/agent/internal/largecluster"
	"kubepulse.example.io/agent/internal/metrics"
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
		// Nodes running a matching canary that is not being deleted, in any phase: worker-1 to
		// worker-15 without worker-7 (deleting) and worker-12 (other app).
		Nodes: 13,
		// The full mesh: every remote canary probes this node.
		Coverage: 4,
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

// TestComputeFullMeshUnchanged: without the sample (below the large-cluster threshold, or mode
// off) the selection is exactly the previous full list.
func TestComputeFullMeshUnchanged(t *testing.T) {
	sel := selector(t)
	pods := []*corev1.Pod{pod("c-self", "worker-1", "10.0.0.1")}
	for i := range 300 {
		pods = append(pods, pod(fmt.Sprintf("c-%d", i), fmt.Sprintf("node-%d", i), fmt.Sprintf("10.1.%d.%d", i/200, i%200+1)))
	}
	full := ComputeSelection(pods, "worker-1", sel, Selection{})
	if full.Sampled || len(full.Remote) != 300 || full.RemoteTotal != 300 || full.Coverage != 300 || full.Nodes != 301 {
		t.Fatalf("full mesh = sampled %v, %d of %d, coverage %d, nodes %d", full.Sampled, len(full.Remote), full.RemoteTotal, full.Coverage, full.Nodes)
	}
	if old := Compute(pods, "worker-1", sel, MaxPeers); !old.equal(full) {
		t.Error("Compute and an empty Selection differ")
	}
	if capped := Compute(pods, "worker-1", sel, 100); len(capped.Remote) != 100 || capped.Coverage != 0 {
		t.Errorf("capped list: %d peers, coverage %d; want 100 and 0 (no guarantee)", len(capped.Remote), capped.Coverage)
	}
}

func TestComputeSample(t *testing.T) {
	sel := selector(t)
	zones := map[string]string{"worker-1": "a"}
	pods := []*corev1.Pod{pod("c-self", "worker-1", "10.0.0.1")}
	for i := range 999 {
		node := fmt.Sprintf("node-%03d", i)
		zones[node] = []string{"a", "b", "c"}[i%3]
		pods = append(pods, pod("c-"+node, node, fmt.Sprintf("10.1.%d.%d", i/200, i%200+1)))
	}
	// During a canary rollout one node briefly runs two Ready canaries: one place on the ring.
	pods = append(pods, pod("c-node-000-new", "node-000", "10.9.0.1", createdAt(5)))
	// A pending canary counts as a node but is no peer.
	pods = append(pods, pod("c-pending", "node-pending", "", pending))
	same := func(n string) bool { return zones[n] == "a" }
	s := Selection{Sample: true, SameZone: 16, CrossZone: 16, SameZoneNode: same}
	got := ComputeSelection(pods, "worker-1", sel, s)
	if !got.Sampled || len(got.Remote) != 32 || got.SameZone != 16 || got.CrossZone != 16 || got.Coverage != 16 {
		t.Fatalf("sample = sampled %v, %d peers (%d same, %d cross), coverage %d", got.Sampled, len(got.Remote), got.SameZone, got.CrossZone, got.Coverage)
	}
	if got.Nodes != 1001 || got.RemoteTotal != 1000 {
		t.Errorf("nodes %d, remote %d; want 1001 nodes (self and the pending one included) and 1000 usable canaries", got.Nodes, got.RemoteTotal)
	}
	if !slices.IsSortedFunc(got.Remote, func(x, y netip.Addr) int { return x.Compare(y) }) {
		t.Error("sampled list is not sorted")
	}
	if slices.Contains(got.Remote, netip.MustParseAddr("10.1.0.1")) && slices.Contains(got.Remote, netip.MustParseAddr("10.9.0.1")) {
		t.Error("both canaries of one node were sampled")
	}
	rev := slices.Clone(pods)
	slices.Reverse(rev)
	if again := ComputeSelection(rev, "worker-1", sel, s); !again.equal(got) {
		t.Error("the sample depends on the listing order")
	}
	// Without a known zone the sample is one class of 32 ring neighbours.
	s.SameZoneNode = nil
	if noZone := ComputeSelection(pods, "worker-1", sel, s); len(noZone.Remote) != 32 || noZone.SameZone != 32 || noZone.CrossZone != 0 {
		t.Errorf("zone unknown: %d peers (%d same, %d cross), want 32 in one class", len(noZone.Remote), noZone.SameZone, noZone.CrossZone)
	}
}

// TestWatcherLargeClusterMode runs the watcher with the large-cluster state and zones: the full
// mesh below the threshold, the sample at it (zones read only then), and back below 90%.
func TestWatcherLargeClusterMode(t *testing.T) {
	cs := fake.NewClientset(pod("c-self", "worker-1", "10.244.1.5"))
	large := largecluster.New(largecluster.Config{AutoThresholdNodes: 10, SameZonePeers: 2, CrossZonePeers: 2, Logger: discard()})
	l := &fakeLister{zone: "a", members: []string{"worker-1", "worker-3", "worker-5", "worker-7", "worker-9"}}
	var w *Watcher
	zones := NewZones(ZonesConfig{Lister: l, Rand: func() float64 { return 0 }, Logger: discard(), OnChange: func() { w.Refresh() }})
	w = NewWatcher(WatcherConfig{
		Pods: cs.CoreV1(), Namespace: ns, Selector: selector(t), NodeName: "worker-1", Debounce: -1, Logger: discard(),
		Zones: zones,
		Select: func(nodes int) Selection {
			large.Observe(nodes)
			if !large.Active() {
				return Selection{}
			}
			sq, cq := large.SamplePeers()
			return Selection{Sample: true, SameZone: sq, CrossZone: cq}
		},
	})
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{}, 2)
	go func() { w.Run(ctx); done <- struct{}{} }()
	go func() { zones.Run(ctx); done <- struct{}{} }()
	defer func() { cancel(); <-done; <-done }()
	// The fake clientset drops objects created between the informer's list and its watch.
	waitFor(t, "initial sync", func() bool { return w.Snapshot().Synced })

	pods := cs.CoreV1().Pods(ns)
	add := func(from, to int) {
		for i := from; i <= to; i++ {
			if _, err := pods.Create(ctx, pod(fmt.Sprintf("c-%d", i), fmt.Sprintf("worker-%d", i), fmt.Sprintf("10.244.%d.5", i)), metav1.CreateOptions{}); err != nil {
				t.Fatalf("create: %v", err)
			}
		}
	}
	add(2, 9) // 9 nodes: below the threshold
	waitFor(t, "full mesh of 8", func() bool { return len(w.Snapshot().Remote) == 8 })
	if snap := w.Snapshot(); snap.Sampled || snap.Nodes != 9 {
		t.Fatalf("below the threshold: sampled %v, nodes %d", snap.Sampled, snap.Nodes)
	}
	if own, _ := l.calls(); own != 0 {
		t.Fatalf("zones read %d times below the threshold", own)
	}
	add(10, 12) // 12 nodes: large-cluster mode
	// The mode turns on at 10 nodes; wait for all 11 remote canaries and the zone reading.
	waitFor(t, "zone-aware sample", func() bool {
		s := w.Snapshot()
		return s.Sampled && s.RemoteTotal == 11 && len(s.Remote) == 4 && s.SameZone == 2 && s.CrossZone == 2
	})
	if own, _ := l.calls(); own == 0 {
		t.Error("zones were not read in large-cluster mode")
	}
	same := map[netip.Addr]bool{}
	for _, n := range []int{3, 5, 7, 9} {
		same[netip.MustParseAddr(fmt.Sprintf("10.244.%d.5", n))] = true
	}
	nSame := 0
	for _, ip := range w.Snapshot().Remote {
		if same[ip] {
			nSame++
		}
	}
	if nSame != 2 {
		t.Errorf("%d sampled peers are in zone a, want 2", nSame)
	}
	var b strings.Builder
	if err := metrics.WriteText(&b, w.Families()); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	for _, want := range []string{
		`kubepulse_agent_peers{node="worker-1",set="remote"} 11`,
		`kubepulse_agent_peers{node="worker-1",set="selected"} 4`,
		`kubepulse_agent_peers{node="worker-1",set="same_zone"} 2`,
		`kubepulse_agent_peers{node="worker-1",set="cross_zone"} 2`,
		`kubepulse_agent_peer_coverage{node="worker-1"} 2`,
	} {
		if !strings.Contains(b.String(), want) {
			t.Errorf("exposition lacks %q:\n%s", want, b.String())
		}
	}
	// Down to 8 nodes, below 90% of the threshold: the full mesh again, and no more zone reads.
	for _, i := range []int{9, 10, 11, 12} {
		if err := pods.Delete(ctx, fmt.Sprintf("c-%d", i), metav1.DeleteOptions{}); err != nil {
			t.Fatalf("delete: %v", err)
		}
	}
	waitFor(t, "full mesh again", func() bool { s := w.Snapshot(); return !s.Sampled && len(s.Remote) == 7 })
	if zones.wanted.Load() {
		t.Error("zones still wanted after large-cluster mode turned off")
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
