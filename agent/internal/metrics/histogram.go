package metrics

import (
	"fmt"
	"math"
	"slices"
	"sync"
)

// ProbeLatencyBuckets are the upper bounds, in seconds, of kubepulse_probe_latency_seconds. They
// span a same-zone round trip (about 1 ms) to the largest probe timeout worth waiting for.
var ProbeLatencyBuckets = []float64{0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5}

// Bucket is one histogram bucket: an upper bound and the cumulative count of observations at or
// below it.
type Bucket struct {
	UpperBound float64
	Count      uint64
}

// HistogramValue is the value of one histogram series. Buckets are in increasing order of upper
// bound with cumulative counts; the +Inf bucket is implied and equals Count.
type HistogramValue struct {
	Buckets []Bucket
	Count   uint64
	Sum     float64
}

// Histogram counts observations into fixed buckets. It is safe for concurrent use.
type Histogram struct {
	bounds []float64

	mu     sync.Mutex
	counts []uint64 // per bucket, not cumulative
	count  uint64
	sum    float64
}

// NewHistogram returns a histogram with the given finite, strictly increasing upper bounds. It
// panics otherwise, which is a programming error.
func NewHistogram(bounds []float64) *Histogram {
	for i, b := range bounds {
		if math.IsNaN(b) || math.IsInf(b, 0) || (i > 0 && b <= bounds[i-1]) { //nolint:gosec // G602: i > 0 is checked first
			panic(fmt.Sprintf("metrics: histogram bounds %v must be finite and strictly increasing", bounds))
		}
	}
	return &Histogram{bounds: slices.Clone(bounds), counts: make([]uint64, len(bounds))}
}

// Observe records one value. NaN is ignored.
func (h *Histogram) Observe(v float64) {
	if math.IsNaN(v) {
		return
	}
	i, _ := slices.BinarySearch(h.bounds, v) // first bound >= v; len(bounds) means +Inf
	h.mu.Lock()
	defer h.mu.Unlock()
	if i < len(h.counts) {
		h.counts[i]++
	}
	h.count++
	h.sum += v
}

// Value returns the cumulative state of the histogram.
func (h *Histogram) Value() *HistogramValue {
	h.mu.Lock()
	defer h.mu.Unlock()
	v := &HistogramValue{Buckets: make([]Bucket, len(h.bounds)), Count: h.count, Sum: h.sum}
	var cum uint64
	for i, b := range h.bounds {
		cum += h.counts[i]
		v.Buckets[i] = Bucket{UpperBound: b, Count: cum}
	}
	return v
}

// HistogramSample pairs d's label names with values and carries h as the sample value. It panics
// like Desc.Sample on a label-count mismatch.
func (d Desc) HistogramSample(h *HistogramValue, labelValues ...string) Sample {
	s := d.Sample(0, labelValues...)
	s.Histogram = h
	return s
}
