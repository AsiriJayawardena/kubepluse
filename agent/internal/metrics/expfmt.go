// Package metrics writes the Prometheus text exposition format (version 0.0.4) and declares
// the metric families of docs/specs/agent-protocol.md ("Metrics").
//
// The writer is small and dependency-free: counters, gauges and histograms with fixed buckets
// (histogram.go). The names, types and labels are declared in spec.go.
package metrics

import (
	"bytes"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"math"
	"net/http"
	"slices"
	"strconv"
	"strings"
	"unicode/utf8"
)

// ContentType is the media type of the text exposition format, version 0.0.4.
const ContentType = "text/plain; version=0.0.4; charset=utf-8"

// Type is the type of a metric family.
type Type string

// Family types. A histogram family's samples carry a HistogramValue and are written as the
// _bucket, _sum and _count series.
const (
	TypeCounter   Type = "counter"
	TypeGauge     Type = "gauge"
	TypeHistogram Type = "histogram"
)

// Label is one label name and its value.
type Label struct {
	Name  string
	Value string
}

// Sample is one series of a family: its labels and current value. Samples of a histogram family
// carry Histogram instead of Value.
type Sample struct {
	Labels    []Label
	Value     float64
	Histogram *HistogramValue
}

// Family is a metric family: name, help text, type and samples.
type Family struct {
	Name    string
	Help    string
	Type    Type
	Samples []Sample
}

var (
	helpEscaper  = strings.NewReplacer(`\`, `\\`, "\n", `\n`)
	labelEscaper = strings.NewReplacer(`\`, `\\`, "\n", `\n`, `"`, `\"`)
)

// WriteText writes families in the text exposition format. It validates every family before
// writing, so w receives either the complete exposition or nothing. Families without samples
// are omitted.
func WriteText(w io.Writer, families []Family) error {
	var buf bytes.Buffer
	if err := appendText(&buf, families); err != nil {
		return err
	}
	_, err := buf.WriteTo(w)
	return err
}

// Handler serves the families returned by gather on every request. When gather returns an
// invalid family it answers 500 and logs the reason.
func Handler(gather func() []Family, logger *slog.Logger) http.Handler {
	if logger == nil {
		logger = slog.Default()
	}
	return http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		var buf bytes.Buffer
		if err := appendText(&buf, gather()); err != nil {
			logger.Error("metrics exposition failed", "err", err)
			http.Error(w, "metrics exposition failed", http.StatusInternalServerError)
			return
		}
		w.Header().Set("Content-Type", ContentType)
		w.Header().Set("Content-Length", strconv.Itoa(buf.Len()))
		_, _ = buf.WriteTo(w)
	})
}

func appendText(buf *bytes.Buffer, families []Family) error {
	seen := make(map[string]struct{}, len(families))
	for i := range families {
		f := &families[i]
		if err := f.validate(); err != nil {
			return err
		}
		if _, dup := seen[f.Name]; dup {
			return fmt.Errorf("metric family %q: declared twice", f.Name)
		}
		seen[f.Name] = struct{}{}
		if len(f.Samples) == 0 {
			continue
		}
		if f.Help != "" {
			buf.WriteString("# HELP ")
			buf.WriteString(f.Name)
			buf.WriteByte(' ')
			buf.WriteString(helpEscaper.Replace(f.Help))
			buf.WriteByte('\n')
		}
		buf.WriteString("# TYPE ")
		buf.WriteString(f.Name)
		buf.WriteByte(' ')
		buf.WriteString(string(f.Type))
		buf.WriteByte('\n')
		for _, s := range f.Samples {
			if f.Type == TypeHistogram {
				appendHistogram(buf, f.Name, s.Labels, s.Histogram)
				continue
			}
			appendSample(buf, f.Name, s.Labels, nil, s.Value)
		}
	}
	return nil
}

// appendSample writes one sample line; extra is appended after labels (the histogram's le).
func appendSample(buf *bytes.Buffer, name string, labels []Label, extra *Label, value float64) {
	buf.WriteString(name)
	if len(labels) > 0 || extra != nil {
		buf.WriteByte('{')
		for j, l := range labels {
			if j > 0 {
				buf.WriteByte(',')
			}
			appendLabel(buf, l)
		}
		if extra != nil {
			if len(labels) > 0 {
				buf.WriteByte(',')
			}
			appendLabel(buf, *extra)
		}
		buf.WriteByte('}')
	}
	buf.WriteByte(' ')
	buf.WriteString(formatValue(value))
	buf.WriteByte('\n')
}

func appendLabel(buf *bytes.Buffer, l Label) {
	buf.WriteString(l.Name)
	buf.WriteString(`="`)
	buf.WriteString(labelEscaper.Replace(l.Value))
	buf.WriteByte('"')
}

// appendHistogram writes the cumulative _bucket series (ending with le="+Inf"), _sum and _count.
func appendHistogram(buf *bytes.Buffer, name string, labels []Label, h *HistogramValue) {
	for _, b := range h.Buckets {
		appendSample(buf, name+"_bucket", labels, &Label{Name: "le", Value: formatValue(b.UpperBound)}, float64(b.Count))
	}
	appendSample(buf, name+"_bucket", labels, &Label{Name: "le", Value: "+Inf"}, float64(h.Count))
	appendSample(buf, name+"_sum", labels, nil, h.Sum)
	appendSample(buf, name+"_count", labels, nil, float64(h.Count))
}

func (f *Family) validate() error {
	if !validMetricName(f.Name) {
		return fmt.Errorf("metric family %q: invalid name", f.Name)
	}
	switch f.Type {
	case TypeGauge, TypeHistogram:
	case TypeCounter:
		if !strings.HasSuffix(f.Name, "_total") {
			return fmt.Errorf("metric family %q: counter names must end in _total", f.Name)
		}
	default:
		return fmt.Errorf("metric family %q: type %q is not supported by this writer", f.Name, f.Type)
	}
	if !utf8.ValidString(f.Help) {
		return fmt.Errorf("metric family %q: help text is not valid UTF-8", f.Name)
	}
	series := make(map[string]struct{}, len(f.Samples))
	for i, s := range f.Samples {
		key, err := seriesKey(s.Labels)
		if err != nil {
			return fmt.Errorf("metric family %q, sample %d: %w", f.Name, i, err)
		}
		if _, dup := series[key]; dup {
			return fmt.Errorf("metric family %q, sample %d: duplicate label set", f.Name, i)
		}
		series[key] = struct{}{}
		if err := validateHistogramSample(f.Type, s); err != nil {
			return fmt.Errorf("metric family %q, sample %d: %w", f.Name, i, err)
		}
	}
	return nil
}

// validateHistogramSample checks that exactly the histogram family's samples carry a histogram,
// that it has no "le" label, and that its buckets are finite, strictly increasing and cumulative.
func validateHistogramSample(t Type, s Sample) error {
	if t != TypeHistogram {
		if s.Histogram != nil {
			return errors.New("only histogram samples carry a histogram value")
		}
		return nil
	}
	h := s.Histogram
	if h == nil {
		return errors.New("histogram sample without a histogram value")
	}
	for _, l := range s.Labels {
		if l.Name == "le" {
			return errors.New(`histogram samples may not use the label "le"`)
		}
	}
	var prev Bucket
	for j, b := range h.Buckets {
		if math.IsNaN(b.UpperBound) || math.IsInf(b.UpperBound, 0) {
			return fmt.Errorf("bucket %d: upper bound must be finite (+Inf is implied)", j)
		}
		if j > 0 && (b.UpperBound <= prev.UpperBound || b.Count < prev.Count) {
			return fmt.Errorf("bucket %d: bounds must increase and counts be cumulative", j)
		}
		prev = b
	}
	if prev.Count > h.Count {
		return errors.New("a bucket count exceeds the total count")
	}
	return nil
}

// seriesKey validates labels and returns a key that is equal for equal label sets in any order.
func seriesKey(labels []Label) (string, error) {
	sorted := slices.Clone(labels)
	slices.SortFunc(sorted, func(a, b Label) int { return strings.Compare(a.Name, b.Name) })
	var key strings.Builder
	for i, l := range sorted {
		if !validLabelName(l.Name) {
			return "", fmt.Errorf("invalid label name %q", l.Name)
		}
		if i > 0 && sorted[i-1].Name == l.Name {
			return "", fmt.Errorf("label %q appears twice", l.Name)
		}
		if !utf8.ValidString(l.Value) {
			return "", fmt.Errorf("label %q: value is not valid UTF-8", l.Name)
		}
		key.WriteString(l.Name)
		key.WriteByte(0xff)
		key.WriteString(l.Value)
		key.WriteByte(0xff)
	}
	return key.String(), nil
}

// validMetricName reports whether s matches [a-zA-Z_:][a-zA-Z0-9_:]*.
func validMetricName(s string) bool {
	if s == "" {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		if !isNameChar(c, i == 0) && c != ':' {
			return false
		}
	}
	return true
}

// validLabelName reports whether s matches [a-zA-Z_][a-zA-Z0-9_]* and does not use the
// reserved "__" prefix.
func validLabelName(s string) bool {
	if s == "" || strings.HasPrefix(s, "__") {
		return false
	}
	for i := 0; i < len(s); i++ {
		if !isNameChar(s[i], i == 0) {
			return false
		}
	}
	return true
}

func isNameChar(c byte, first bool) bool {
	switch {
	case c >= 'a' && c <= 'z', c >= 'A' && c <= 'Z', c == '_':
		return true
	case c >= '0' && c <= '9':
		return !first
	default:
		return false
	}
}

func formatValue(v float64) string {
	switch {
	case math.IsNaN(v):
		return "NaN"
	case math.IsInf(v, 1):
		return "+Inf"
	case math.IsInf(v, -1):
		return "-Inf"
	default:
		return strconv.FormatFloat(v, 'g', -1, 64)
	}
}
