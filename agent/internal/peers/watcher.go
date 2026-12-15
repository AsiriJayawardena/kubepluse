// Package peers discovers the canary pods and keeps the local canary's peer list current
// (docs/specs/agent-protocol.md, "Canary").
//
// Watcher watches the canary pods in the agent's namespace by label selector and splits them into
// the local canary (spec.nodeName equals this node) and the remote ones. Pusher sends the remote
// pod IPs to the local canary with PUT /peers every 30 s and whenever the set changes, so the
// canary needs no API access and no DNS for discovery. The probes sub-system reads the same
// snapshot for its host-network targets.
package peers

import (
	"cmp"
	"context"
	"hash/fnv"
	"log/slog"
	"net/netip"
	"slices"
	"sync/atomic"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/labels"
	"k8s.io/apimachinery/pkg/runtime"
	"k8s.io/apimachinery/pkg/watch"
	corev1client "k8s.io/client-go/kubernetes/typed/core/v1"
	"k8s.io/client-go/tools/cache"
	"k8s.io/utils/clock"

	"kubepulse.example.io/agent/internal/canary"
)

// MaxPeers is the most remote canaries sent in one PUT /peers (the canary's limit).
const MaxPeers = canary.MaxPeers

// DefaultDebounce coalesces bursts of pod events (a DaemonSet rollout) into one recomputation.
const DefaultDebounce = time.Second

// Snapshot is the current view of the canary pods.
type Snapshot struct {
	// Synced is false until the informer has listed the canary pods once.
	Synced bool
	// Local is the pod IP of this node's canary; invalid when there is none.
	Local netip.Addr
	// Remote are the pod IPs of the Ready canaries on other nodes: deduplicated, sorted, at most
	// MaxPeers.
	Remote []netip.Addr
	// RemoteTotal is the number of usable remote canaries before the cap.
	RemoteTotal int
}

func (s Snapshot) equal(o Snapshot) bool {
	return s.Synced == o.Synced && s.Local == o.Local && s.RemoteTotal == o.RemoteTotal && slices.Equal(s.Remote, o.Remote)
}

// WatcherConfig configures a Watcher.
type WatcherConfig struct {
	// Pods lists and watches pods (the agent's main client: QPS 5, burst 10).
	Pods corev1client.PodsGetter
	// Namespace is the agent's namespace, where the canary DaemonSet runs.
	Namespace string
	// Selector is the canary pods' label selector.
	Selector labels.Selector
	// NodeName is this node.
	NodeName string
	// OnChange, when set, is called after the snapshot changes. It must not block.
	OnChange func()
	// Debounce defaults to DefaultDebounce; a negative value recomputes on every event.
	Debounce time.Duration
	// Clock defaults to the real clock; Logger to slog.Default().
	Clock  clock.WithTicker
	Logger *slog.Logger
}

// Watcher keeps a Snapshot of the canary pods.
type Watcher struct {
	cfg     WatcherConfig
	snap    atomic.Pointer[Snapshot]
	changed chan struct{}
}

// NewWatcher returns a Watcher. It panics when Pods or Selector is nil.
func NewWatcher(cfg WatcherConfig) *Watcher {
	if cfg.Pods == nil || cfg.Selector == nil {
		panic("peers: Pods and Selector are required")
	}
	if cfg.Debounce == 0 {
		cfg.Debounce = DefaultDebounce
	}
	if cfg.Clock == nil {
		cfg.Clock = clock.RealClock{}
	}
	if cfg.Logger == nil {
		cfg.Logger = slog.Default()
	}
	w := &Watcher{cfg: cfg, changed: make(chan struct{}, 1)}
	w.snap.Store(&Snapshot{})
	return w
}

// Snapshot returns the current view. Callers must not modify Remote.
func (w *Watcher) Snapshot() Snapshot { return *w.snap.Load() }

// Run watches the canary pods until ctx is done. Each run builds a fresh informer, so the
// supervisor can restart it after a panic.
func (w *Watcher) Run(ctx context.Context) {
	sel := w.cfg.Selector.String()
	pods := w.cfg.Pods.Pods(w.cfg.Namespace)
	lw := &cache.ListWatch{
		ListFunc: func(opts metav1.ListOptions) (runtime.Object, error) {
			opts.LabelSelector = sel
			return pods.List(ctx, opts)
		},
		WatchFunc: func(opts metav1.ListOptions) (watch.Interface, error) {
			opts.LabelSelector = sel
			return pods.Watch(ctx, opts)
		},
	}
	inf := cache.NewSharedIndexInformer(lw, &corev1.Pod{}, 0, cache.Indexers{})
	// Keep only what the snapshot needs: with 5,000 canaries a full Pod each would not fit the
	// agent's memory budget.
	if err := inf.SetTransform(trimPod); err != nil {
		w.cfg.Logger.Error("cannot set the canary pod transform", "err", err)
		return
	}
	signal := func(any) { w.signal() }
	if _, err := inf.AddEventHandler(cache.ResourceEventHandlerFuncs{
		AddFunc: signal, UpdateFunc: func(_, obj any) { signal(obj) }, DeleteFunc: signal,
	}); err != nil {
		w.cfg.Logger.Error("cannot watch the canary pods", "err", err)
		return
	}
	done := make(chan struct{})
	go func() {
		defer close(done)
		inf.Run(ctx.Done())
	}()
	defer func() { <-done }()
	if !cache.WaitForCacheSync(ctx.Done(), inf.HasSynced) {
		return
	}
	w.update(inf.GetStore())
	for {
		select {
		case <-ctx.Done():
			return
		case <-w.changed:
		}
		if w.cfg.Debounce > 0 {
			t := w.cfg.Clock.NewTimer(w.cfg.Debounce)
			select {
			case <-ctx.Done():
				t.Stop()
				return
			case <-t.C():
			}
		}
		w.update(inf.GetStore())
	}
}

func (w *Watcher) signal() {
	select {
	case w.changed <- struct{}{}:
	default:
	}
}

// update recomputes the snapshot from the informer's store and reports a change.
func (w *Watcher) update(store cache.Store) {
	var pods []*corev1.Pod
	for _, obj := range store.List() {
		if p, ok := obj.(*corev1.Pod); ok {
			pods = append(pods, p)
		}
	}
	next := Compute(pods, w.cfg.NodeName, w.cfg.Selector, MaxPeers)
	prev := w.snap.Load()
	if next.equal(*prev) {
		return
	}
	w.snap.Store(&next)
	if next.RemoteTotal > len(next.Remote) && prev.RemoteTotal <= len(prev.Remote) {
		w.cfg.Logger.Warn("more remote canaries than one peer list holds; sending a deterministic subset",
			"remote", next.RemoteTotal, "sent", len(next.Remote))
	}
	if prev.Local != next.Local {
		w.cfg.Logger.Info("local canary changed", "local", addrString(next.Local), "remote", len(next.Remote))
	} else {
		w.cfg.Logger.Debug("canary peers changed", "remote", len(next.Remote))
	}
	if w.cfg.OnChange != nil {
		w.cfg.OnChange()
	}
}

func addrString(a netip.Addr) string {
	if !a.IsValid() {
		return ""
	}
	return a.String()
}

// trimPod keeps the fields Compute reads.
func trimPod(obj any) (any, error) {
	p, ok := obj.(*corev1.Pod)
	if !ok {
		return obj, nil // tombstones (DeletedFinalStateUnknown) pass through
	}
	out := &corev1.Pod{
		ObjectMeta: metav1.ObjectMeta{
			Name: p.Name, Namespace: p.Namespace, UID: p.UID, ResourceVersion: p.ResourceVersion,
			Labels: p.Labels, CreationTimestamp: p.CreationTimestamp, DeletionTimestamp: p.DeletionTimestamp,
		},
		Spec:   corev1.PodSpec{NodeName: p.Spec.NodeName},
		Status: corev1.PodStatus{Phase: p.Status.Phase, PodIP: p.Status.PodIP},
	}
	for _, c := range p.Status.Conditions {
		if c.Type == corev1.PodReady {
			out.Status.Conditions = []corev1.PodCondition{{Type: c.Type, Status: c.Status}}
		}
	}
	return out, nil
}

// Compute splits the canary pods into the local canary and the remote peers.
//
//   - Usable: matches the selector, not being deleted, phase Running, with a primary pod IP that
//     is a unicast literal (the canary rejects the whole list otherwise).
//   - Local: the usable pod on nodeName; the newest when a rollout briefly leaves two.
//   - Remote: usable pods on other nodes whose Ready condition is True. A canary on a node that
//     went NotReady loses Ready, so a node reboot during an upgrade does not read as a network
//     failure on every other node.
//   - More than maxPeers remote IPs: each node keeps the maxPeers that rank lowest by a hash of
//     (node name, IP), a stable subset that differs per node so that together the nodes still
//     cover every peer. Large-cluster mode will replace this with zone-aware sampling here.
func Compute(pods []*corev1.Pod, nodeName string, sel labels.Selector, maxPeers int) Snapshot {
	snap := Snapshot{Synced: true}
	var local *corev1.Pod
	var localIP netip.Addr
	seen := map[netip.Addr]bool{}
	var remote []netip.Addr
	for _, p := range pods {
		if sel != nil && !sel.Matches(labels.Set(p.Labels)) {
			continue
		}
		ip, ok := usable(p)
		if !ok {
			continue
		}
		if p.Spec.NodeName == nodeName {
			if local == nil || newer(p, local) {
				local, localIP = p, ip
			}
			continue
		}
		if !ready(p) || seen[ip] {
			continue
		}
		seen[ip] = true
		remote = append(remote, ip)
	}
	snap.Local = localIP
	if localIP.IsValid() && seen[localIP] {
		remote = slices.DeleteFunc(remote, func(a netip.Addr) bool { return a == localIP })
	}
	snap.RemoteTotal = len(remote)
	if len(remote) > maxPeers {
		type ranked struct {
			ip   netip.Addr
			rank uint64
		}
		rs := make([]ranked, len(remote))
		for i, ip := range remote {
			h := fnv.New64a()
			_, _ = h.Write([]byte(nodeName))
			_, _ = h.Write(ip.AsSlice())
			rs[i] = ranked{ip: ip, rank: h.Sum64()}
		}
		slices.SortFunc(rs, func(a, b ranked) int { return cmp.Or(cmp.Compare(a.rank, b.rank), a.ip.Compare(b.ip)) })
		remote = remote[:maxPeers]
		for i := range remote {
			remote[i] = rs[i].ip
		}
	}
	slices.SortFunc(remote, func(a, b netip.Addr) int { return a.Compare(b) })
	snap.Remote = remote
	return snap
}

func usable(p *corev1.Pod) (netip.Addr, bool) {
	if p.DeletionTimestamp != nil || p.Status.Phase != corev1.PodRunning {
		return netip.Addr{}, false
	}
	ip, err := netip.ParseAddr(p.Status.PodIP)
	if err != nil || ip.Zone() != "" {
		return netip.Addr{}, false
	}
	ip = ip.Unmap()
	if ip.IsUnspecified() || ip.IsLoopback() || ip.IsMulticast() {
		return netip.Addr{}, false
	}
	return ip, true
}

func ready(p *corev1.Pod) bool {
	for _, c := range p.Status.Conditions {
		if c.Type == corev1.PodReady {
			return c.Status == corev1.ConditionTrue
		}
	}
	return false
}

func newer(a, b *corev1.Pod) bool {
	if !a.CreationTimestamp.Equal(&b.CreationTimestamp) {
		return b.CreationTimestamp.Before(&a.CreationTimestamp)
	}
	return a.Name > b.Name
}
