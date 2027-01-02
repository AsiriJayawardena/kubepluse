package peers

import (
	"fmt"
	"math/rand/v2"
	"net/netip"
	"slices"
	"testing"
)

// cluster is a simulated cluster: node names and their zones ("" for no zone label).
type cluster struct {
	nodes []string
	zone  map[string]string
}

// newCluster names n nodes and spreads them over zones by the given weights (zone i gets about
// weights[i]/sum of the nodes, in a fixed interleaved order).
func newCluster(n int, zones []string, weights []int) cluster {
	c := cluster{zone: map[string]string{}}
	total := 0
	for _, w := range weights {
		total += w
	}
	for i := range n {
		name := fmt.Sprintf("node-%05d", i)
		c.nodes = append(c.nodes, name)
		slot := (i * 7919) % total // a fixed scramble, so zones interleave by name
		for z, w := range weights {
			if slot < w {
				c.zone[name] = zones[z]
				break
			}
			slot -= w
		}
	}
	return c
}

func (c cluster) ring() ring {
	entries := make([]ringEntry, len(c.nodes))
	for i, n := range c.nodes {
		entries[i] = ringEntry{pos: ringPos(n), node: n, ip: ipFor(i)}
	}
	return newRing(entries)
}

func ipFor(i int) netip.Addr {
	return netip.AddrFrom4([4]byte{10, byte(64 + i/65536), byte(i / 256 % 256), byte(i % 256)}) //nolint:gosec // G115: test clusters are small
}

// sameZone is node q's view when it knows the zones: nil without a zone label.
func (c cluster) sameZone(q string) func(string) bool {
	zq := c.zone[q]
	if zq == "" {
		return nil
	}
	return func(n string) bool { return c.zone[n] == zq }
}

type samples map[string][]string

// sampleAll runs every node's walk. view returns node q's classification.
func sampleAll(r ring, nodes []string, view func(q string) func(string) bool, sq, cq int) samples {
	out := samples{}
	for _, q := range nodes {
		res := r.sample(q, view(q), sq, cq)
		names := make([]string, len(res.peers))
		for i, e := range res.peers {
			names[i] = e.node
		}
		out[q] = names
	}
	return out
}

// inDegree counts, for every node, the other nodes whose sample holds it.
func (s samples) inDegree(nodes []string) map[string]int {
	in := make(map[string]int, len(nodes))
	for _, n := range nodes {
		in[n] = 0
	}
	for q, peers := range s {
		for _, p := range peers {
			if p == q {
				panic("a node sampled itself")
			}
			in[p]++
		}
	}
	return in
}

func minOf(m map[string]int) int {
	lo := -1
	for _, v := range m {
		if lo < 0 || v < lo {
			lo = v
		}
	}
	return lo
}

// TestSampleCoverageAndZoneMix: over simulated clusters of 1,000 and 5,000 nodes, every node is
// probed by at least K = min(sameZone, crossZone) others, each sample has its zone mix, and the
// cross-zone part reaches more than one other zone.
func TestSampleCoverageAndZoneMix(t *testing.T) {
	const sq, cq = DefaultSamePeersForTest, DefaultCrossPeersForTest
	k := min(sq, cq)
	for _, tc := range []struct {
		name    string
		n       int
		zones   []string
		weights []int
		// balanced: the cross-zone part should reach both other zones on nearly every walk.
		balanced bool
	}{
		{"1,000 nodes, three equal zones", 1000, []string{"a", "b", "c"}, []int{1, 1, 1}, true},
		{"5,000 nodes, three equal zones", 5000, []string{"a", "b", "c"}, []int{1, 1, 1}, true},
		{"5,000 nodes, a 1% zone", 5000, []string{"small", "b", "c"}, []int{1, 49, 50}, false},
		{"1,000 nodes, a 3-node zone", 1000, []string{"tiny", "b", "c"}, []int{3, 498, 499}, false},
		{"1,000 nodes, no zone labels", 1000, []string{""}, []int{1}, false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			c := newCluster(tc.n, tc.zones, tc.weights)
			r := c.ring()
			s := sampleAll(r, c.nodes, c.sameZone, sq, cq)
			if lo := minOf(s.inDegree(c.nodes)); lo < k {
				t.Fatalf("a node is probed by %d others, want at least %d", lo, k)
			}
			size := map[string]int{}
			for _, n := range c.nodes {
				size[c.zone[n]]++
			}
			bothOthers, withOthers := 0, 0
			for _, q := range c.nodes {
				peers := s[q]
				if len(peers) != sq+cq {
					t.Fatalf("%s samples %d peers, want %d", q, len(peers), sq+cq)
				}
				same := 0
				others := map[string]bool{}
				for _, p := range peers {
					if c.zone[p] == c.zone[q] {
						same++
					} else {
						others[c.zone[p]] = true
					}
				}
				// A zone smaller than the quota is taken whole and lends the rest to the
				// cross-zone part; without a zone there is one class and the whole budget.
				wantSame := min(size[c.zone[q]]-1, sq)
				if c.zone[q] == "" {
					wantSame = sq + cq
				}
				if same != wantSame {
					t.Fatalf("%s (zone %q of %d) has %d same-zone peers, want %d", q, c.zone[q], size[c.zone[q]], same, wantSame)
				}
				if tc.balanced {
					withOthers++
					if len(others) == 2 {
						bothOthers++
					}
				}
			}
			// The cross-zone part follows the ring, not a per-zone quota (an agent knows only its
			// own zone's members), so other zones appear in proportion to their size; with equal
			// zones nearly every walk reaches both.
			if withOthers > 0 && float64(bothOthers) < 0.99*float64(withOthers) {
				t.Errorf("only %d of %d samples reach both other zones", bothOthers, withOthers)
			}
		})
	}
}

// Quotas the tests use (the chart defaults).
const (
	DefaultSamePeersForTest  = 16
	DefaultCrossPeersForTest = 16
)

// TestSampleCoverageWithMixedZoneKnowledge: the coverage bound holds even when agents disagree
// about zones (some know none, some hold a stale membership), because it rests on the ring only.
func TestSampleCoverageWithMixedZoneKnowledge(t *testing.T) {
	c := newCluster(1000, []string{"a", "b", "c"}, []int{1, 1, 1})
	r := c.ring()
	rng := rand.New(rand.NewPCG(1, 2)) //nolint:gosec // test data only
	views := map[string]func(string) bool{}
	for _, q := range c.nodes {
		switch rng.IntN(3) {
		case 0: // no zone known
			views[q] = nil
		case 1: // stale: a fifth of its zone looks cross-zone
			zq := c.zone[q]
			views[q] = func(n string) bool { return c.zone[n] == zq && ringPos(n)%5 != 0 }
		default:
			views[q] = c.sameZone(q)
		}
	}
	s := sampleAll(r, c.nodes, func(q string) func(string) bool { return views[q] }, 16, 16)
	if lo := minOf(s.inDegree(c.nodes)); lo < 16 {
		t.Fatalf("a node is probed by %d others, want at least 16", lo)
	}
}

// TestSampleCoverageProperty checks the bound on many small random clusters: every node is
// probed by at least min(sameQuota, crossQuota, n-1) others, whatever the zones and views.
func TestSampleCoverageProperty(t *testing.T) {
	rng := rand.New(rand.NewPCG(7, 11)) //nolint:gosec // test data only
	for trial := range 400 {
		n := 2 + rng.IntN(60)
		sq, cq := 1+rng.IntN(6), 1+rng.IntN(6)
		zones := 1 + rng.IntN(4)
		c := cluster{zone: map[string]string{}}
		for i := range n {
			name := fmt.Sprintf("t%d-n%d", trial, i)
			c.nodes = append(c.nodes, name)
			if z := rng.IntN(zones + 1); z < zones {
				c.zone[name] = fmt.Sprintf("z%d", z)
			}
		}
		r := c.ring()
		known := map[string]bool{}
		for _, q := range c.nodes {
			known[q] = rng.IntN(4) != 0
		}
		view := func(q string) func(string) bool {
			if !known[q] {
				return nil
			}
			return c.sameZone(q)
		}
		s := sampleAll(r, c.nodes, view, sq, cq)
		want := min(sq, cq, n-1)
		in := s.inDegree(c.nodes)
		if lo := minOf(in); lo < want {
			t.Fatalf("trial %d (n=%d, quotas %d/%d, %d zones): a node is probed by %d others, want at least %d",
				trial, n, sq, cq, zones, lo, want)
		}
		for q, peers := range s {
			if len(peers) > sq+cq {
				t.Fatalf("trial %d: %s samples %d peers, more than %d", trial, q, len(peers), sq+cq)
			}
		}
	}
}

// TestSampleIsDeterministic: the same membership gives the same samples, whatever the order the
// informer lists the pods in.
func TestSampleIsDeterministic(t *testing.T) {
	c := newCluster(1000, []string{"a", "b", "c"}, []int{1, 1, 1})
	a := sampleAll(c.ring(), c.nodes, c.sameZone, 16, 16)
	shuffled := slices.Clone(c.nodes)
	rng := rand.New(rand.NewPCG(3, 4)) //nolint:gosec // test data only
	rng.Shuffle(len(shuffled), func(i, j int) { shuffled[i], shuffled[j] = shuffled[j], shuffled[i] })
	entries := make([]ringEntry, len(shuffled))
	for i, n := range shuffled {
		entries[i] = ringEntry{pos: ringPos(n), node: n}
	}
	b := sampleAll(newRing(entries), c.nodes, c.sameZone, 16, 16)
	for _, q := range c.nodes {
		if !slices.Equal(a[q], b[q]) {
			t.Fatalf("%s: samples differ between two listings of the same membership", q)
		}
	}
}

// TestSampleChurn: 1% of the nodes leaving and 1% joining change only a small part of the
// samples, because a walk moves by at most one place per change.
func TestSampleChurn(t *testing.T) {
	c := newCluster(5000, []string{"a", "b", "c"}, []int{1, 1, 1})
	before := sampleAll(c.ring(), c.nodes, c.sameZone, 16, 16)

	after := cluster{zone: map[string]string{}}
	removed := map[string]bool{}
	for i, n := range c.nodes {
		if i%100 == 0 {
			removed[n] = true
			continue
		}
		after.nodes = append(after.nodes, n)
		after.zone[n] = c.zone[n]
	}
	for i := range 50 {
		n := fmt.Sprintf("new-%03d", i)
		after.nodes = append(after.nodes, n)
		after.zone[n] = []string{"a", "b", "c"}[i%3]
	}
	got := sampleAll(after.ring(), after.nodes, after.sameZone, 16, 16)

	changed, entries, untouched, maxChanged := 0, 0, 0, 0
	for q, peers := range got {
		old, ok := before[q]
		if !ok {
			continue // a new node
		}
		prev := map[string]bool{}
		for _, p := range old {
			prev[p] = true
		}
		n := 0
		for _, p := range peers {
			if !prev[p] {
				n++
			}
		}
		changed += n
		entries += len(peers)
		maxChanged = max(maxChanged, n)
		if n == 0 {
			untouched++
		}
	}
	frac := float64(changed) / float64(entries)
	t.Logf("churn of 1%% out and 1%% in: %d of %d sample entries changed (%.2f%%), %d of %d samples untouched, at most %d per sample",
		changed, entries, 100*frac, untouched, len(before)-len(removed), maxChanged)
	// Each of the 100 changes moves about 32 walks by one place: about 2% of the entries.
	if frac > 0.04 {
		t.Errorf("%.2f%% of the sample entries changed, want at most 4%%", 100*frac)
	}
	if float64(untouched) < 0.4*float64(len(before)-len(removed)) {
		t.Errorf("only %d samples were untouched", untouched)
	}
	if maxChanged > 6 {
		t.Errorf("a sample changed %d peers, want at most 6", maxChanged)
	}
}

func TestSampleEdges(t *testing.T) {
	if got := ring(nil).sample("a", nil, 4, 4); len(got.peers) != 0 {
		t.Errorf("empty ring sampled %v", got.peers)
	}
	c := newCluster(5, []string{"x", "y"}, []int{1, 1})
	r := c.ring()
	// A ring smaller than the budget: every other node, self excluded.
	got := r.sample(c.nodes[0], c.sameZone(c.nodes[0]), 4, 4)
	if len(got.peers) != 4 || got.same+got.cross != 4 {
		t.Errorf("small ring: %d peers (%d same, %d cross), want the 4 others", len(got.peers), got.same, got.cross)
	}
	for _, e := range got.peers {
		if e.node == c.nodes[0] {
			t.Error("sampled itself")
		}
	}
	// A node that is not on the ring (its own canary is not Ready) still walks from its place.
	if got := r.sample("outsider", nil, 1, 1); len(got.peers) != 2 {
		t.Errorf("outsider sampled %d peers, want 2", len(got.peers))
	}
	if got := r.sample(c.nodes[0], nil, 0, 0); len(got.peers) != 0 {
		t.Error("a zero budget sampled peers")
	}
	// Similar names get different places (determinism: TestSampleIsDeterministic).
	if ringPos("node-00001") == ringPos("node-00002") {
		t.Error("two node names share a ring place")
	}
}
