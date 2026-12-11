// Package metrics writes the Prometheus text exposition format (version 0.0.4) and declares
// the metric families of docs/specs/agent-protocol.md ("Metrics").
//
// The writer is a small, dependency-free Phase 0 stand-in. Phase 2 replaces it with the
// Prometheus Go client and keeps the names, types and labels declared in spec.go.
package metrics

import (
	"bytes"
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

// Family types. The writer supports counters and gauges; histograms are declared for the
// spec but only Phase 2's Prometheus client writes them.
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

// Sample is one series of a family: its labels and current value.
type Sample struct {
	Labels []Label
	Value  float64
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
			buf.WriteString(f.Name)
			if len(s.Labels) > 0 {
				buf.WriteByte('{')
				for j, l := range s.Labels {
					if j > 0 {
						buf.WriteByte(',')
					}
					buf.WriteString(l.Name)
					buf.WriteString(`="`)
					buf.WriteString(labelEscaper.Replace(l.Value))
					buf.WriteByte('"')
				}
				buf.WriteByte('}')
			}
			buf.WriteByte(' ')
			buf.WriteString(formatValue(s.Value))
			buf.WriteByte('\n')
		}
	}
	return nil
}

func (f *Family) validate() error {
	if !validMetricName(f.Name) {
		return fmt.Errorf("metric family %q: invalid name", f.Name)
	}
	switch f.Type {
	case TypeGauge:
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
