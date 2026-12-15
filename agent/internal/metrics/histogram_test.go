package metrics

import (
	"bytes"
	"math"
	"sync"
	"testing"
)

func TestHistogramObserveAndValue(t *testing.T) {
	h := NewHistogram([]float64{0.01, 0.1, 1})
	for _, v := range []float64{0.005, 0.01, 0.05, 0.5, 2, math.NaN()} {
		h.Observe(v)
	}
	got := h.Value()
	want := []Bucket{{0.01, 2}, {0.1, 3}, {1, 4}}
	if len(got.Buckets) != len(want) {
		t.Fatalf("buckets = %+v", got.Buckets)
	}
	for i := range want {
		if got.Buckets[i] != want[i] {
			t.Errorf("bucket %d = %+v, want %+v (an observation equal to a bound counts in it)", i, got.Buckets[i], want[i])
		}
	}
	if got.Count != 5 || math.Abs(got.Sum-2.565) > 1e-9 {
		t.Errorf("count %d sum %v, want 5 and 2.565 (NaN ignored)", got.Count, got.Sum)
	}
}

func TestHistogramConcurrent(t *testing.T) {
	h := NewHistogram(ProbeLatencyBuckets)
	var wg sync.WaitGroup
	for range 8 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for range 1000 {
				h.Observe(0.003)
				_ = h.Value()
			}
		}()
	}
	wg.Wait()
	if c := h.Value().Count; c != 8000 {
		t.Fatalf("count = %d, want 8000", c)
	}
}

func TestNewHistogramRejectsBadBounds(t *testing.T) {
	assertPanics(t, "decreasing", func() { NewHistogram([]float64{1, 0.5}) })
	assertPanics(t, "duplicate", func() { NewHistogram([]float64{1, 1}) })
	assertPanics(t, "infinite", func() { NewHistogram([]float64{1, math.Inf(1)}) })
}

func TestWriteHistogram(t *testing.T) {
	h := NewHistogram([]float64{0.005, 0.1})
	h.Observe(0.002)
	h.Observe(0.25)
	f := ProbeLatencySeconds.Family()
	f.Samples = []Sample{ProbeLatencySeconds.HistogramSample(h.Value(), "worker-1", "cross_node_host")}
	var buf bytes.Buffer
	if err := WriteText(&buf, []Family{f}); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	want := `# HELP kubepulse_probe_latency_seconds Probe round-trip latency in seconds.
# TYPE kubepulse_probe_latency_seconds histogram
kubepulse_probe_latency_seconds_bucket{node="worker-1",probe="cross_node_host",le="0.005"} 1
kubepulse_probe_latency_seconds_bucket{node="worker-1",probe="cross_node_host",le="0.1"} 1
kubepulse_probe_latency_seconds_bucket{node="worker-1",probe="cross_node_host",le="+Inf"} 2
kubepulse_probe_latency_seconds_sum{node="worker-1",probe="cross_node_host"} 0.252
kubepulse_probe_latency_seconds_count{node="worker-1",probe="cross_node_host"} 2
`
	if buf.String() != want {
		t.Fatalf("exposition mismatch\n--- got ---\n%s\n--- want ---\n%s", buf.String(), want)
	}
	checkExposition(t, buf.String())

	// A histogram without labels writes only le.
	f.Samples = []Sample{{Histogram: &HistogramValue{}}}
	buf.Reset()
	if err := WriteText(&buf, []Family{f}); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	checkExposition(t, buf.String())
}
