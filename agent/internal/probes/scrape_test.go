package probes

import (
	"bytes"
	"math"
	"strings"
	"testing"

	"kubepulse.example.io/agent/internal/metrics"
)

// canaryExposition is what a canary on node "canary-node" writes: its own build info and peer
// metrics, its three probes, and a cross_node_host series that the agent must ignore.
func canaryExposition(t *testing.T) string {
	t.Helper()
	h := metrics.NewHistogram([]float64{0.01, 0.1})
	h.Observe(0.004)
	h.Observe(0.05)
	h.Observe(3)
	ratio := metrics.ProbeSuccessRatio.Family()
	ratio.Samples = []metrics.Sample{
		metrics.ProbeSuccessRatio.Sample(0.75, "canary-node", ProbeCrossNodePod, "canary"),
		metrics.ProbeSuccessRatio.Sample(1, "canary-node", ProbeDNS, "canary"),
		metrics.ProbeSuccessRatio.Sample(0, "canary-node", ProbeLargePayload, "canary"),
		metrics.ProbeSuccessRatio.Sample(0.1, "canary-node", ProbeCrossNodeHost, "canary"),
	}
	latency := metrics.ProbeLatencySeconds.Family()
	latency.Samples = []metrics.Sample{
		metrics.ProbeLatencySeconds.HistogramSample(h.Value(), "canary-node", ProbeCrossNodePod),
		metrics.ProbeLatencySeconds.HistogramSample(h.Value(), "canary-node", ProbeCrossNodeHost),
	}
	peers := metrics.CanaryPeers.Family()
	peers.Samples = []metrics.Sample{metrics.CanaryPeers.Sample(3)}
	var buf bytes.Buffer
	if err := metrics.WriteText(&buf, []metrics.Family{
		metrics.BuildInfo(metrics.CanaryBuildInfo, "v", "c"), peers, ratio, latency,
	}); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	return buf.String()
}

func TestParseCanaryMetrics(t *testing.T) {
	res, err := ParseCanaryMetrics(strings.NewReader(canaryExposition(t)))
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	want := map[string]float64{ProbeCrossNodePod: 0.75, ProbeDNS: 1, ProbeLargePayload: 0}
	if len(res.Ratios) != len(want) {
		t.Fatalf("ratios = %v, want %v (cross_node_host from a canary is ignored)", res.Ratios, want)
	}
	for k, v := range want {
		if got, ok := res.Ratios[k]; !ok || got != v {
			t.Errorf("ratio %s = %v, %v; want %v", k, got, ok, v)
		}
	}
	if len(res.Latency) != 1 {
		t.Fatalf("latency = %v, want only cross_node_pod", res.Latency)
	}
	h := res.Latency[ProbeCrossNodePod]
	if h == nil || h.Count != 3 || len(h.Buckets) != 2 || h.Buckets[0] != (metrics.Bucket{UpperBound: 0.01, Count: 1}) ||
		h.Buckets[1] != (metrics.Bucket{UpperBound: 0.1, Count: 2}) || math.Abs(h.Sum-3.054) > 1e-9 {
		t.Errorf("cross_node_pod histogram = %+v", h)
	}
}

func TestParseCanaryMetricsEdgeCases(t *testing.T) {
	const name = "kubepulse_probe_success_ratio"
	tests := []struct {
		name      string
		text      string
		wantRatio map[string]float64
		wantHist  int
		wantErr   string
	}{
		{
			name: "timestamps, escapes, spacing and label order",
			text: "# a comment\n" +
				name + `{ source = "canary" , probe="dns", node="n\"1\\x\n"} 0.5 1700000000000` + "\n" +
				name + `{probe="cross_node_pod",source="canary",} 1` + "\n",
			wantRatio: map[string]float64{ProbeDNS: 0.5, ProbeCrossNodePod: 1},
		},
		{
			name: "out-of-range, NaN and non-canary sources are dropped",
			text: name + `{probe="dns",source="canary"} 1.5` + "\n" +
				name + `{probe="cross_node_pod",source="canary"} NaN` + "\n" +
				name + `{probe="large_payload",source="agent"} 1` + "\n" +
				name + `{probe="bogus",source="canary"} 1` + "\n",
			wantRatio: map[string]float64{},
		},
		{
			name: "incomplete or non-cumulative histograms are dropped",
			text: `kubepulse_probe_latency_seconds_bucket{probe="dns",le="0.1"} 2` + "\n" +
				`kubepulse_probe_latency_seconds_bucket{probe="dns",le="+Inf"} 2` + "\n" +
				`kubepulse_probe_latency_seconds_count{probe="dns"} 2` + "\n" +
				`kubepulse_probe_latency_seconds_bucket{probe="large_payload",le="0.1"} 3` + "\n" +
				`kubepulse_probe_latency_seconds_bucket{probe="large_payload",le="1"} 2` + "\n" +
				`kubepulse_probe_latency_seconds_bucket{probe="large_payload",le="+Inf"} 3` + "\n" +
				`kubepulse_probe_latency_seconds_sum{probe="large_payload"} 1` + "\n" +
				`kubepulse_probe_latency_seconds_count{probe="large_payload"} 3` + "\n" +
				`kubepulse_probe_latency_seconds_bucket{probe="cross_node_pod",le="+Inf"} 1` + "\n" +
				`kubepulse_probe_latency_seconds_sum{probe="cross_node_pod"} 0.2` + "\n" +
				`kubepulse_probe_latency_seconds_count{probe="cross_node_pod"} 1` + "\n",
			wantRatio: map[string]float64{},
			wantHist:  1, // only cross_node_pod, with just the +Inf bucket
		},
		{name: "unquoted label value", text: name + `{probe=dns} 1` + "\n", wantErr: "not quoted"},
		{name: "unterminated label value", text: name + `{probe="dns} 1` + "\n", wantErr: "unterminated"},
		{name: "duplicate label", text: name + `{probe="dns",probe="dns"} 1` + "\n", wantErr: "twice"},
		{name: "bad escape", text: name + `{probe="d\ns\q"} 1` + "\n", wantErr: "escape"},
		{name: "value not a number", text: name + `{probe="dns"} high` + "\n", wantErr: "not a number"},
		{name: "missing value", text: name + `{probe="dns"}` + "\n", wantErr: "want a value"},
		{name: "bucket without le", text: `kubepulse_probe_latency_seconds_bucket{probe="dns"} 1` + "\n", wantErr: `"le"`},
		{name: "unrelated malformed lines are skipped", text: "other_metric{{{ nonsense\n", wantRatio: map[string]float64{}},
		{name: "body too large", text: strings.Repeat("# padding padding padding\n", MaxScrapeBytes/20), wantErr: "exceeds"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			res, err := ParseCanaryMetrics(strings.NewReader(tc.text))
			if tc.wantErr != "" {
				if err == nil || !strings.Contains(err.Error(), tc.wantErr) {
					t.Fatalf("error %v, want %q", err, tc.wantErr)
				}
				return
			}
			if err != nil {
				t.Fatalf("parse: %v", err)
			}
			if len(res.Ratios) != len(tc.wantRatio) {
				t.Fatalf("ratios = %v, want %v", res.Ratios, tc.wantRatio)
			}
			for k, v := range tc.wantRatio {
				if res.Ratios[k] != v {
					t.Errorf("ratio %s = %v, want %v", k, res.Ratios[k], v)
				}
			}
			if len(res.Latency) != tc.wantHist {
				t.Errorf("histograms = %v, want %d", res.Latency, tc.wantHist)
			}
		})
	}
}
