package peers

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"maps"
	"math/rand/v2"
	"sync/atomic"
	"time"

	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/apimachinery/pkg/labels"
	"k8s.io/apimachinery/pkg/util/validation"
	"k8s.io/client-go/rest"
	"k8s.io/utils/clock"

	"kubepulse.example.io/agent/internal/kube"
)

// ZoneLabel is the well-known Node label that names the node's zone.
const ZoneLabel = "topology.kubernetes.io/zone"

// Zone refresh timing (agent-protocol.md, "Sampled canary peers").
const (
	// DefaultZoneRefresh is how often the zone membership is read while the sample is on. Zones
	// of existing nodes do not change; a new node of this zone counts as cross-zone until then.
	DefaultZoneRefresh = 30 * time.Minute
	zoneRetry          = time.Minute
	zoneTimeout        = 30 * time.Second
)

// ZoneLister reads zone membership from the API server.
type ZoneLister interface {
	// OwnZone returns this node's topology.kubernetes.io/zone label, "" when it has none.
	OwnZone(ctx context.Context) (string, error)
	// NodesInZone returns the names of the nodes that carry that zone label.
	NodesInZone(ctx context.Context, zone string) ([]string, error)
}

// ZonesConfig configures Zones.
type ZonesConfig struct {
	Lister ZoneLister
	// Refresh defaults to DefaultZoneRefresh; each wait is drawn from [0.9, 1.0] of it.
	Refresh time.Duration
	// OnChange, when set, is called after the membership changed. It must not block.
	OnChange func()
	// Clock defaults to the real clock; Rand (jitter, [0, 1)) to math/rand/v2; Logger to
	// slog.Default().
	Clock  clock.WithTicker
	Rand   func() float64
	Logger *slog.Logger
}

// zoneView is one reading: this node's zone and the nodes that share it.
type zoneView struct {
	zone    string
	members map[string]struct{}
}

// Zones keeps this node's zone and the names of the nodes in it, for the large-cluster sample.
// It reads them only while the sample is on (Want), at start and every Refresh: one cached get
// of this Node and one label-selected list of Nodes in the Table form without objects, so the
// answer carries names and a few printed columns, not whole Nodes.
type Zones struct {
	cfg    ZonesConfig
	view   atomic.Pointer[zoneView]
	wanted atomic.Bool
	wake   chan struct{}

	// Only Run's goroutine touches these.
	failures int
}

// NewZones returns Zones. It panics when Lister is nil.
func NewZones(cfg ZonesConfig) *Zones {
	if cfg.Lister == nil {
		panic("peers: Zones needs a Lister")
	}
	if cfg.Refresh <= 0 {
		cfg.Refresh = DefaultZoneRefresh
	}
	if cfg.Clock == nil {
		cfg.Clock = clock.RealClock{}
	}
	if cfg.Rand == nil {
		cfg.Rand = rand.Float64 // jitter only
	}
	if cfg.Logger == nil {
		cfg.Logger = slog.Default()
	}
	return &Zones{cfg: cfg, wake: make(chan struct{}, 1)}
}

// Want starts (true) or pauses (false) the refreshes. It never blocks.
func (z *Zones) Want(on bool) {
	if !on {
		z.wanted.Store(false)
		return
	}
	if !z.wanted.Swap(true) {
		select {
		case z.wake <- struct{}{}:
		default:
		}
	}
}

// Zone returns this node's zone, "" while unknown.
func (z *Zones) Zone() string {
	if v := z.view.Load(); v != nil {
		return v.zone
	}
	return ""
}

// SameZone returns a membership test for this node's zone, or nil while the zone is unknown (not
// read yet, or the node has no zone label): the sample then ignores zones.
func (z *Zones) SameZone() func(node string) bool {
	v := z.view.Load()
	if v == nil || v.zone == "" {
		return nil
	}
	return func(node string) bool {
		_, ok := v.members[node]
		return ok
	}
}

// Run refreshes the membership while it is wanted, until ctx is done.
func (z *Zones) Run(ctx context.Context) {
	for {
		for !z.wanted.Load() {
			select {
			case <-ctx.Done():
				return
			case <-z.wake:
			}
		}
		wait := z.refresh(ctx)
		if ctx.Err() != nil {
			return
		}
		t := z.cfg.Clock.NewTimer(wait)
		select {
		case <-ctx.Done():
			t.Stop()
			return
		case <-t.C():
		}
	}
}

// refresh reads the membership once and returns the wait before the next reading: the jittered
// refresh interval, or a backoff (1 min doubling, capped at the interval) after a failure. A
// failure keeps the previous membership.
func (z *Zones) refresh(ctx context.Context) time.Duration {
	rctx, cancel := context.WithTimeout(ctx, zoneTimeout)
	defer cancel()
	next, err := z.read(rctx)
	if err != nil {
		if ctx.Err() != nil {
			return 0 // shutting down
		}
		if z.failures == 0 {
			z.cfg.Logger.Warn("cannot read the zone membership; the peer sample keeps its last view", "err", err)
		} else {
			z.cfg.Logger.Debug("zone membership still unreadable", "err", err)
		}
		wait := z.cfg.Refresh
		if z.failures < 16 {
			wait = min(zoneRetry<<z.failures, z.cfg.Refresh)
		}
		z.failures++
		return wait
	}
	if z.failures > 0 {
		z.cfg.Logger.Info("zone membership readable again", "failedAttempts", z.failures)
	}
	z.failures = 0
	prev := z.view.Swap(next)
	if prev == nil || prev.zone != next.zone || !maps.Equal(prev.members, next.members) {
		if next.zone == "" {
			z.cfg.Logger.Info("this node has no " + ZoneLabel + " label; the peer sample ignores zones")
		} else {
			z.cfg.Logger.Info("zone membership read", "zone", next.zone, "nodes", len(next.members))
		}
		if z.cfg.OnChange != nil {
			z.cfg.OnChange()
		}
	}
	return time.Duration(float64(z.cfg.Refresh) * (1 - 0.1*z.cfg.Rand()))
}

func (z *Zones) read(ctx context.Context) (*zoneView, error) {
	zone, err := z.cfg.Lister.OwnZone(ctx)
	if err != nil {
		return nil, fmt.Errorf("read this node's zone: %w", err)
	}
	v := &zoneView{zone: zone, members: map[string]struct{}{}}
	if zone == "" {
		return v, nil
	}
	names, err := z.cfg.Lister.NodesInZone(ctx, zone)
	if err != nil {
		return nil, fmt.Errorf("list the nodes of zone %q: %w", zone, err)
	}
	for _, n := range names {
		v.members[n] = struct{}{}
	}
	return v, nil
}

// tableAccept asks the API server for the Table form of a list (as kubectl get does).
const tableAccept = "application/json;as=Table;v=v1;g=meta.k8s.io"

// APIZoneLister reads zones through the API: this Node through the cached getter, and the nodes
// of a zone as a Table without objects (includeObject=None), served from the watch cache
// (resourceVersion "0"), so each row is a name and a few printed columns. RBAC: nodes get and
// list, which the agent's ClusterRole already grants.
type APIZoneLister struct {
	// Node reads this Node (kube.NewNodeGetter).
	Node kube.NodeGetter
	// Client is the core/v1 REST client (CoreV1().RESTClient()).
	Client rest.Interface
}

// OwnZone implements ZoneLister.
func (l APIZoneLister) OwnZone(ctx context.Context) (string, error) {
	node, err := l.Node.GetNode(ctx)
	if err != nil {
		return "", err
	}
	return node.Labels[ZoneLabel], nil
}

// NodesInZone implements ZoneLister.
func (l APIZoneLister) NodesInZone(ctx context.Context, zone string) ([]string, error) {
	if errs := validation.IsValidLabelValue(zone); len(errs) > 0 {
		return nil, errors.New("the zone label value is not a valid label value")
	}
	sel := labels.SelectorFromSet(labels.Set{ZoneLabel: zone}).String()
	raw, err := l.Client.Get().Resource("nodes").
		Param("labelSelector", sel).
		Param("resourceVersion", "0").
		Param("includeObject", "None").
		SetHeader("Accept", tableAccept).
		Do(ctx).Raw()
	if err != nil {
		return nil, err
	}
	return tableNames(raw)
}

// tableNames returns the name column of a metav1.Table in JSON.
func tableNames(raw []byte) ([]string, error) {
	var t metav1.Table
	if err := json.Unmarshal(raw, &t); err != nil {
		return nil, fmt.Errorf("node list is not JSON: %w", err)
	}
	if t.Kind != "Table" {
		return nil, fmt.Errorf("node list came back as %q, not a Table", t.Kind)
	}
	col := -1
	for i, c := range t.ColumnDefinitions {
		if c.Format == "name" || (col < 0 && c.Name == "Name") {
			col = i
			if c.Format == "name" {
				break
			}
		}
	}
	if col < 0 {
		return nil, errors.New("node Table has no name column")
	}
	names := make([]string, 0, len(t.Rows))
	for _, row := range t.Rows {
		if col < len(row.Cells) {
			if s, ok := row.Cells[col].(string); ok && s != "" {
				names = append(names, s)
			}
		}
	}
	return names, nil
}
