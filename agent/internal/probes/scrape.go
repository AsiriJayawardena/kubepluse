package probes

import (
	"bufio"
	"errors"
	"fmt"
	"io"
	"math"
	"slices"
	"strconv"
	"strings"

	"kubepulse.example.io/agent/internal/metrics"
)

// Probe names (the "probe" label of kubepulse_probe_*; agent-protocol.md, "Metrics").
const (
	ProbeCrossNodePod  = "cross_node_pod"
	ProbeCrossNodeHost = "cross_node_host"
	ProbeDNS           = "dns"
	ProbeLargePayload  = "large_payload"
)

// CanaryProbes are the probes the canary runs. The agent re-exports only these from the canary's
// /metrics, so a canary can never shadow the agent's own cross_node_host series.
var CanaryProbes = []string{ProbeCrossNodePod, ProbeDNS, ProbeLargePayload}

// Scrape limits: the canary's exposition is a few kilobytes.
const (
	MaxScrapeBytes = 1 << 20
	maxLineBytes   = 64 << 10
)

// CanaryResults are the probe results parsed from the local canary's /metrics.
type CanaryResults struct {
	// Ratios are kubepulse_probe_success_ratio by probe.
	Ratios map[string]float64
	// Latency are kubepulse_probe_latency_seconds by probe.
	Latency map[string]*metrics.HistogramValue
	// Attempts are kubepulse_probe_attempts_total by probe; Failures kubepulse_probe_failures_total
	// by probe and reason (only the known reasons).
	Attempts map[string]float64
	Failures map[failKey]float64
}

var (
	ratioName    = metrics.ProbeSuccessRatio.Name
	latencyName  = metrics.ProbeLatencySeconds.Name
	attemptsName = metrics.ProbeAttemptsTotal.Name
	failuresName = metrics.ProbeFailuresTotal.Name
)

// histogramParts collects one probe's latency series while parsing.
type histogramParts struct {
	buckets  map[float64]float64
	sum      float64
	count    float64
	hasSum   bool
	hasCount bool
}

// ParseCanaryMetrics reads the canary's text exposition and returns the results of CanaryProbes.
// Other families and probes are ignored. Values that are out of range, and histograms that are
// incomplete or not cumulative, are dropped. It fails when the body exceeds MaxScrapeBytes or a
// relevant line does not parse.
func ParseCanaryMetrics(r io.Reader) (CanaryResults, error) {
	res := CanaryResults{
		Ratios: map[string]float64{}, Latency: map[string]*metrics.HistogramValue{},
		Attempts: map[string]float64{}, Failures: map[failKey]float64{},
	}
	hists := map[string]*histogramParts{}
	lr := &io.LimitedReader{R: r, N: MaxScrapeBytes + 1}
	sc := bufio.NewScanner(lr)
	sc.Buffer(make([]byte, 0, 4096), maxLineBytes)
	for sc.Scan() {
		line := strings.TrimSpace(sc.Text())
		if line == "" || line[0] == '#' {
			continue
		}
		name, rest := splitName(line)
		if name != ratioName && name != attemptsName && name != failuresName && !strings.HasPrefix(name, latencyName+"_") {
			continue
		}
		labels, value, err := parseSample(rest)
		if err != nil {
			return CanaryResults{}, fmt.Errorf("canary metrics: %s: %w", name, err)
		}
		probe := labels["probe"]
		if !slices.Contains(CanaryProbes, probe) {
			continue
		}
		switch name {
		case attemptsName:
			if labels["source"] == "canary" && wholeCount(value) {
				res.Attempts[probe] = value
			}
		case failuresName:
			if labels["source"] == "canary" && wholeCount(value) && slices.Contains(Reasons, labels["reason"]) {
				res.Failures[failKey{probe, labels["reason"]}] = value
			}
		case ratioName:
			if labels["source"] == "canary" && value >= 0 && value <= 1 {
				res.Ratios[probe] = value
			}
		case latencyName + "_bucket", latencyName + "_sum", latencyName + "_count":
			h := hists[probe]
			if h == nil {
				h = &histogramParts{buckets: map[float64]float64{}}
				hists[probe] = h
			}
			if err := h.add(strings.TrimPrefix(name, latencyName+"_"), labels["le"], value); err != nil {
				return CanaryResults{}, fmt.Errorf("canary metrics: %s: %w", name, err)
			}
		}
	}
	if err := sc.Err(); err != nil {
		return CanaryResults{}, fmt.Errorf("canary metrics: %w", err)
	}
	if lr.N <= 0 {
		return CanaryResults{}, fmt.Errorf("canary metrics: body exceeds %d bytes", MaxScrapeBytes)
	}
	for probe, h := range hists {
		if v, ok := h.value(); ok {
			res.Latency[probe] = v
		}
	}
	return res, nil
}

func (h *histogramParts) add(part, le string, v float64) error {
	switch part {
	case "bucket":
		bound, err := parseFloat(le)
		if err != nil {
			return errors.New(`bucket without a valid "le" label`)
		}
		h.buckets[bound] = v
	case "sum":
		h.sum, h.hasSum = v, true
	case "count":
		h.count, h.hasCount = v, true
	}
	return nil
}

// value assembles a HistogramValue. It requires _count, _sum and the +Inf bucket, whole
// non-negative counts, and cumulative buckets that end at the count.
func (h *histogramParts) value() (*metrics.HistogramValue, bool) {
	inf, hasInf := h.buckets[math.Inf(1)]
	if !h.hasCount || !h.hasSum || !hasInf || !wholeCount(h.count) || inf != h.count {
		return nil, false
	}
	bounds := make([]float64, 0, len(h.buckets))
	for b := range h.buckets {
		if !math.IsInf(b, 1) {
			bounds = append(bounds, b)
		}
	}
	slices.Sort(bounds)
	v := &metrics.HistogramValue{Count: uint64(h.count), Sum: h.sum}
	prev := 0.0
	for _, b := range bounds {
		c := h.buckets[b]
		if math.IsNaN(b) || math.IsInf(b, -1) || !wholeCount(c) || c < prev || c > h.count {
			return nil, false
		}
		v.Buckets = append(v.Buckets, metrics.Bucket{UpperBound: b, Count: uint64(c)})
		prev = c
	}
	return v, true
}

func wholeCount(v float64) bool {
	return v >= 0 && v <= 1<<53 && v == math.Trunc(v)
}

// splitName splits a sample line into the metric name and the rest.
func splitName(line string) (name, rest string) {
	i := strings.IndexAny(line, "{ \t")
	if i < 0 {
		return line, ""
	}
	return line[:i], line[i:]
}

// parseSample parses `{l="v",...} value [timestamp]` (labels optional).
func parseSample(s string) (map[string]string, float64, error) {
	labels := map[string]string{}
	s = strings.TrimLeft(s, " \t")
	if strings.HasPrefix(s, "{") {
		var err error
		s, err = parseLabels(s[1:], labels)
		if err != nil {
			return nil, 0, err
		}
	}
	fields := strings.Fields(s)
	if len(fields) < 1 || len(fields) > 2 {
		return nil, 0, errors.New("want a value and an optional timestamp")
	}
	v, err := parseFloat(fields[0])
	if err != nil {
		return nil, 0, errors.New("value is not a number")
	}
	return labels, v, nil
}

// parseLabels parses `l="v",...}` into labels and returns the text after the closing brace.
func parseLabels(s string, labels map[string]string) (string, error) {
	for {
		s = strings.TrimLeft(s, " \t")
		if strings.HasPrefix(s, "}") {
			return s[1:], nil
		}
		eq := strings.IndexByte(s, '=')
		if eq <= 0 {
			return "", errors.New("malformed label")
		}
		name := strings.TrimSpace(s[:eq])
		s = strings.TrimLeft(s[eq+1:], " \t")
		if !strings.HasPrefix(s, `"`) {
			return "", errors.New("label value is not quoted")
		}
		var b strings.Builder
		i := 1
		closed := false
		for i < len(s) {
			c := s[i]
			if c == '\\' && i+1 < len(s) {
				switch s[i+1] {
				case 'n':
					b.WriteByte('\n')
				case '\\', '"':
					b.WriteByte(s[i+1])
				default:
					return "", errors.New("invalid escape in label value")
				}
				i += 2
				continue
			}
			if c == '"' {
				closed = true
				i++
				break
			}
			b.WriteByte(c)
			i++
		}
		if !closed {
			return "", errors.New("unterminated label value")
		}
		if _, dup := labels[name]; dup {
			return "", errors.New("label appears twice")
		}
		labels[name] = b.String()
		s = strings.TrimPrefix(strings.TrimLeft(s[i:], " \t"), ",")
	}
}

// parseFloat parses a Prometheus float, including +Inf, -Inf and NaN.
func parseFloat(s string) (float64, error) {
	switch s {
	case "+Inf", "Inf":
		return math.Inf(1), nil
	case "-Inf":
		return math.Inf(-1), nil
	}
	return strconv.ParseFloat(s, 64)
}
