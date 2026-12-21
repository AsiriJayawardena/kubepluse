package peers

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"

	corev1 "k8s.io/api/core/v1"
	metav1 "k8s.io/apimachinery/pkg/apis/meta/v1"
	"k8s.io/client-go/kubernetes"
	"k8s.io/client-go/rest"
	testingclock "k8s.io/utils/clock/testing"

	"kubepulse.example.io/agent/internal/kube/kubetest"
)

// fakeLister is a ZoneLister with counted calls.
type fakeLister struct {
	mu      sync.Mutex
	zone    string
	members []string
	err     error
	own     int
	lists   int
}

func (f *fakeLister) OwnZone(context.Context) (string, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.own++
	if f.err != nil {
		return "", f.err
	}
	return f.zone, nil
}

func (f *fakeLister) NodesInZone(_ context.Context, zone string) ([]string, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.lists++
	if f.err != nil {
		return nil, f.err
	}
	if zone != f.zone {
		return nil, errors.New("wrong zone asked")
	}
	return slices.Clone(f.members), nil
}

func (f *fakeLister) calls() (own, lists int) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.own, f.lists
}

func (f *fakeLister) set(fn func(*fakeLister)) {
	f.mu.Lock()
	defer f.mu.Unlock()
	fn(f)
}

func TestZonesRefreshOnlyWhileWanted(t *testing.T) {
	fc := testingclock.NewFakeClock(time.Date(2026, 12, 20, 10, 0, 0, 0, time.UTC))
	l := &fakeLister{zone: "zone-a", members: []string{"worker-1", "worker-2"}}
	var changes sync.WaitGroup
	changes.Add(1)
	var once sync.Once
	z := NewZones(ZonesConfig{
		Lister: l, Clock: fc, Rand: func() float64 { return 0 }, Logger: discard(),
		OnChange: func() { once.Do(changes.Done) },
	})
	if z.SameZone() != nil || z.Zone() != "" {
		t.Fatal("membership known before the first reading")
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() { z.Run(ctx); close(done) }()
	defer func() { cancel(); <-done }()

	time.Sleep(20 * time.Millisecond)
	if own, lists := l.calls(); own != 0 || lists != 0 {
		t.Fatalf("read %d/%d times before Want(true)", own, lists)
	}
	z.Want(true)
	changes.Wait()
	same := z.SameZone()
	if same == nil || !same("worker-2") || same("worker-9") || z.Zone() != "zone-a" {
		t.Fatalf("membership after the first reading is wrong (zone %q)", z.Zone())
	}
	waitFor(t, "refresh timer", fc.HasWaiters)
	fc.Step(DefaultZoneRefresh - time.Second)
	if own, _ := l.calls(); own != 1 {
		t.Fatalf("refreshed %d times before the interval", own)
	}
	l.set(func(f *fakeLister) { f.members = append(f.members, "worker-3") })
	fc.Step(time.Second)
	waitFor(t, "second reading", func() bool { _, lists := l.calls(); return lists == 2 })
	waitFor(t, "new member", func() bool { s := z.SameZone(); return s != nil && s("worker-3") })

	// Paused: the running wait ends, and no reading follows.
	z.Want(false)
	waitFor(t, "refresh timer", fc.HasWaiters)
	fc.Step(DefaultZoneRefresh)
	time.Sleep(20 * time.Millisecond)
	if own, _ := l.calls(); own != 2 {
		t.Fatalf("read %d times while paused, want 2", own)
	}
	z.Want(true)
	waitFor(t, "reading after Want(true)", func() bool { own, _ := l.calls(); return own == 3 })
}

func TestZonesFailureKeepsLastViewAndBacksOff(t *testing.T) {
	fc := testingclock.NewFakeClock(time.Date(2026, 12, 20, 10, 0, 0, 0, time.UTC))
	l := &fakeLister{zone: "zone-a", members: []string{"worker-2"}}
	z := NewZones(ZonesConfig{Lister: l, Clock: fc, Rand: func() float64 { return 0 }, Logger: discard()})
	ctx := context.Background()
	if wait := z.refresh(ctx); wait != DefaultZoneRefresh {
		t.Fatalf("wait after success = %v, want %v", wait, DefaultZoneRefresh)
	}
	l.set(func(f *fakeLister) { f.err = errors.New("apiserver unavailable") })
	for i, want := range []time.Duration{time.Minute, 2 * time.Minute, 4 * time.Minute, 8 * time.Minute, 16 * time.Minute, DefaultZoneRefresh, DefaultZoneRefresh} {
		if got := z.refresh(ctx); got != want {
			t.Errorf("failure %d: wait %v, want %v", i+1, got, want)
		}
	}
	if s := z.SameZone(); s == nil || !s("worker-2") {
		t.Error("a failed reading dropped the last membership")
	}
	l.set(func(f *fakeLister) { f.err = nil })
	if got := z.refresh(ctx); got != DefaultZoneRefresh {
		t.Errorf("wait after recovery = %v", got)
	}
}

func TestZonesWithoutZoneLabel(t *testing.T) {
	l := &fakeLister{}
	z := NewZones(ZonesConfig{Lister: l, Rand: func() float64 { return 0 }, Logger: discard()})
	z.refresh(context.Background())
	if z.SameZone() != nil {
		t.Error("a node without a zone label has a same-zone test")
	}
	if _, lists := l.calls(); lists != 0 {
		t.Errorf("listed nodes %d times without a zone", lists)
	}
}

// TestAPIZoneLister checks the request the agent sends for a zone's nodes (Table form, no
// objects, watch cache, label selector) and the parsing of the answer.
func TestAPIZoneLister(t *testing.T) {
	var gotPath, gotAccept string
	var gotQuery map[string][]string
	reply := func(w http.ResponseWriter) {
		table := metav1.Table{
			TypeMeta: metav1.TypeMeta{Kind: "Table", APIVersion: "meta.k8s.io/v1"},
			ColumnDefinitions: []metav1.TableColumnDefinition{
				{Name: "Name", Type: "string", Format: "name"},
				{Name: "Status", Type: "string"},
			},
			Rows: []metav1.TableRow{
				{Cells: []any{"worker-1", "Ready"}},
				{Cells: []any{"worker-2", "Ready"}},
				{Cells: []any{""}},
				{Cells: []any{}},
			},
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(table)
	}
	nodeList := false
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotPath, gotAccept, gotQuery = r.URL.Path, r.Header.Get("Accept"), r.URL.Query()
		if nodeList {
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"kind":"NodeList","apiVersion":"v1","items":[]}`))
			return
		}
		reply(w)
	}))
	defer srv.Close()
	cs, err := kubernetes.NewForConfig(&rest.Config{Host: srv.URL})
	if err != nil {
		t.Fatalf("client: %v", err)
	}
	node := kubetest.Node("worker-1", "uid-1", corev1.NodeSystemInfo{})
	node.Labels = map[string]string{ZoneLabel: "eu-west-1a"}
	l := APIZoneLister{Node: kubetest.StaticNode(node, nil), Client: cs.CoreV1().RESTClient()}
	ctx := context.Background()

	zone, err := l.OwnZone(ctx)
	if err != nil || zone != "eu-west-1a" {
		t.Fatalf("OwnZone = %q, %v", zone, err)
	}
	names, err := l.NodesInZone(ctx, zone)
	if err != nil {
		t.Fatalf("NodesInZone: %v", err)
	}
	if !slices.Equal(names, []string{"worker-1", "worker-2"}) {
		t.Errorf("names = %v", names)
	}
	if gotPath != "/api/v1/nodes" {
		t.Errorf("path = %q", gotPath)
	}
	if !strings.Contains(gotAccept, "as=Table") || !strings.Contains(gotAccept, "g=meta.k8s.io") {
		t.Errorf("Accept = %q, want the Table form", gotAccept)
	}
	for key, want := range map[string]string{
		"labelSelector": ZoneLabel + "=eu-west-1a", "resourceVersion": "0", "includeObject": "None",
	} {
		if got := gotQuery[key]; len(got) != 1 || got[0] != want {
			t.Errorf("query %s = %v, want %q", key, got, want)
		}
	}

	nodeList = true
	if _, err := l.NodesInZone(ctx, zone); err == nil || !strings.Contains(err.Error(), "not a Table") {
		t.Errorf("a NodeList answer gave err %v, want a not-a-Table error", err)
	}
	gotPath = ""
	if _, err := l.NodesInZone(ctx, "bad zone,x=y"); err == nil || gotPath != "" {
		t.Errorf("an invalid zone value was sent (err %v, path %q)", err, gotPath)
	}
	if _, err := (APIZoneLister{Node: kubetest.StaticNode(nil, errors.New("no node"))}).OwnZone(ctx); err == nil {
		t.Error("OwnZone hid the Node error")
	}
}

func TestTableNames(t *testing.T) {
	for _, tc := range []struct {
		raw     string
		want    []string
		wantErr bool
	}{
		{`{"kind":"Table","columnDefinitions":[{"name":"Name","type":"string"}],"rows":[{"cells":["a"]}]}`, []string{"a"}, false},
		{`{"kind":"Table","columnDefinitions":[{"name":"Age","type":"string"},{"name":"N","type":"string","format":"name"}],"rows":[{"cells":["1d","b"]}]}`, []string{"b"}, false},
		{`{"kind":"Table","columnDefinitions":[{"name":"Age","type":"string"}],"rows":[]}`, nil, true},
		{`not json`, nil, true},
	} {
		got, err := tableNames([]byte(tc.raw))
		if (err != nil) != tc.wantErr || (!tc.wantErr && !slices.Equal(got, tc.want)) {
			t.Errorf("tableNames(%s) = %v, %v", tc.raw, got, err)
		}
	}
}
