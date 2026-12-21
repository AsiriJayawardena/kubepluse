package peers

import (
	"cmp"
	"hash/fnv"
	"net/netip"
	"slices"
	"sort"
)

// The zone-aware peer sample of large-cluster mode (docs/specs/agent-protocol.md, "Large-cluster
// mode", "Sampled canary peers").
//
// Every node with a Ready remote canary sits on one hash ring, placed by its node name. A node
// walks the ring clockwise from its own place and takes the first sameZone peers of its own zone
// and the first crossZone peers of other zones. When one class runs short, the other may use
// the rest of the budget (sameZone + crossZone in total).
//
// Coverage. Let K = min(sameZone, crossZone). Take any node q and the node p that is j places
// after q on the ring, j <= K. Of the j-1 nodes between them, however q classifies them, at most
// j-1 are in p's class (same or cross, from q's view), so p is at most the j-th of its class on
// q's walk, and j <= K <= that class's quota (or the class is taken whole). So every node is
// probed by each of the K nodes before it on the ring: at least K others, whatever the zones and
// whether each agent knows them, as long as the agents see the same set of canaries.
//
// Stability. Places depend only on node names, so a restart (of the agent or of a canary with a
// new IP) changes nothing. A node joining or leaving shifts a walk by at most one place, so it
// changes about sameZone + crossZone samples by one peer each.

// ringEntry is one remote canary on the ring.
type ringEntry struct {
	pos  uint64
	node string
	ip   netip.Addr
}

// ringSalt separates the ring's hash from any other use of FNV over node names.
const ringSalt = "kubepulse-peer-ring\x00"

// ringPos places a node on the ring: FNV-64a over a fixed prefix and the node name, mixed with
// the splitmix64 finalizer so that names differing only in their last characters spread out.
func ringPos(node string) uint64 {
	h := fnv.New64a()
	_, _ = h.Write([]byte(ringSalt))
	_, _ = h.Write([]byte(node))
	return mix64(h.Sum64())
}

func mix64(x uint64) uint64 {
	x ^= x >> 30
	x *= 0xbf58476d1ce4e5b9
	x ^= x >> 27
	x *= 0x94d049bb133111eb
	x ^= x >> 31
	return x
}

// ring is a list of entries sorted by (pos, node), one per node.
type ring []ringEntry

// newRing sorts entries into a ring. Node names must be unique.
func newRing(entries []ringEntry) ring {
	r := ring(entries)
	slices.SortFunc(r, func(a, b ringEntry) int { return cmp.Or(cmp.Compare(a.pos, b.pos), cmp.Compare(a.node, b.node)) })
	return r
}

// sampled is the outcome of one walk.
type sampled struct {
	peers       []ringEntry
	same, cross int
}

// sample walks the ring clockwise from self's place. sameZone(node) reports whether a node is
// in self's zone; nil means self's zone is unknown, and every peer is then one class (same).
// It returns at most sameQuota + crossQuota peers: the first sameQuota of self's zone and the
// first crossQuota of other zones, a short class leaving its unused quota to the other. self is
// skipped if it is on the ring.
func (r ring) sample(self string, sameZone func(node string) bool, sameQuota, crossQuota int) sampled {
	n := len(r)
	if n == 0 || sameQuota+crossQuota <= 0 {
		return sampled{}
	}
	total := sameQuota + crossQuota
	p := ringPos(self)
	start := sort.Search(n, func(i int) bool {
		e := r[i]
		return e.pos > p || (e.pos == p && e.node > self)
	})
	var same, cross []ringEntry
	for k := range n {
		e := r[(start+k)%n]
		if e.node == self {
			continue
		}
		if sameZone == nil || sameZone(e.node) {
			if len(same) < total {
				same = append(same, e)
			}
		} else if len(cross) < total {
			cross = append(cross, e)
		}
		// Both quotas are filled: neither class can lend the other anything any more. Without
		// zones there is one class, and it is done at the whole budget.
		if (len(same) >= sameQuota && len(cross) >= crossQuota) || (sameZone == nil && len(same) >= total) {
			break
		}
	}
	// A class with fewer peers than its quota leaves the rest to the other class. When the walk
	// stopped early, len(cross) >= crossQuota, so sameTake is min(len(same), sameQuota).
	sameTake := min(len(same), max(sameQuota, total-len(cross)))
	crossTake := min(len(cross), total-sameTake)
	out := make([]ringEntry, 0, sameTake+crossTake)
	out = append(out, same[:sameTake]...)
	out = append(out, cross[:crossTake]...)
	return sampled{peers: out, same: sameTake, cross: crossTake}
}
