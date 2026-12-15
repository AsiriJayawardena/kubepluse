package metrics

import (
	"bytes"
	"context"
	"io"
	"log/slog"
	"math"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strings"
	"testing"
)

func goldenFamilies() []Family {
	return []Family{
		{
			Name: "kubepulse_test_total", Help: "Counts things.", Type: TypeCounter,
			Samples: []Sample{
				{Labels: []Label{{Name: "result", Value: "accepted"}}, Value: 3},
				{Labels: []Label{{Name: "result", Value: "invalid"}}, Value: 0},
			},
		},
		{
			Name: "kubepulse_test_ratio", Help: "Help with \\ backslash\nand newline.", Type: TypeGauge,
			Samples: []Sample{
				{
					Labels: []Label{
						{Name: "path", Value: `C:\tmp`},
						{Name: "quote", Value: `say "hi"`},
						{Name: "multi", Value: "a\nb"},
					},
					Value: 0.25,
				},
				{Value: math.Inf(1)},
			},
		},
		{Name: "kubepulse_test_empty", Help: "Families without samples are omitted.", Type: TypeGauge},
		{
			Name: "kubepulse_test_special", Type: TypeGauge,
			Samples: []Sample{
				{Labels: []Label{{Name: "v", Value: "nan"}}, Value: math.NaN()},
				{Labels: []Label{{Name: "v", Value: "neg_inf"}}, Value: math.Inf(-1)},
				{Labels: []Label{{Name: "v", Value: "big"}}, Value: 1e21},
				{Labels: []Label{{Name: "v", Value: "int"}}, Value: 65536},
				{Labels: []Label{{Name: "v", Value: "utf8"}, {Name: "w", Value: "nœud-1"}}, Value: -0.5},
			},
		},
	}
}

const goldenText = `# HELP kubepulse_test_total Counts things.
# TYPE kubepulse_test_total counter
kubepulse_test_total{result="accepted"} 3
kubepulse_test_total{result="invalid"} 0
# HELP kubepulse_test_ratio Help with \\ backslash\nand newline.
# TYPE kubepulse_test_ratio gauge
kubepulse_test_ratio{path="C:\\tmp",quote="say \"hi\"",multi="a\nb"} 0.25
kubepulse_test_ratio +Inf
# TYPE kubepulse_test_special gauge
kubepulse_test_special{v="nan"} NaN
kubepulse_test_special{v="neg_inf"} -Inf
kubepulse_test_special{v="big"} 1e+21
kubepulse_test_special{v="int"} 65536
kubepulse_test_special{v="utf8",w="nœud-1"} -0.5
`

func TestWriteTextGolden(t *testing.T) {
	var buf bytes.Buffer
	if err := WriteText(&buf, goldenFamilies()); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	if got := buf.String(); got != goldenText {
		t.Fatalf("exposition mismatch\n--- got ---\n%s\n--- want ---\n%s", got, goldenText)
	}
	checkExposition(t, buf.String())
}

func TestWriteTextRejectsInvalidFamilies(t *testing.T) {
	sample := func(labels ...Label) Sample { return Sample{Labels: labels, Value: 1} }
	gauge := func(name string, samples ...Sample) Family {
		return Family{Name: name, Type: TypeGauge, Samples: samples}
	}
	tests := []struct {
		name     string
		families []Family
		wantErr  string
	}{
		{"empty name", []Family{gauge("")}, "invalid name"},
		{"name starts with digit", []Family{gauge("1kubepulse")}, "invalid name"},
		{"name with dash", []Family{gauge("kubepulse-agent")}, "invalid name"},
		{"missing type", []Family{{Name: "kubepulse_x"}}, "not supported"},
		{"summary", []Family{{Name: "kubepulse_x_seconds", Type: "summary"}}, "not supported"},
		{
			"histogram sample without a histogram value",
			[]Family{{Name: "kubepulse_x_seconds", Type: TypeHistogram, Samples: []Sample{sample()}}},
			"without a histogram value",
		},
		{
			"gauge sample with a histogram value",
			[]Family{gauge("kubepulse_x", Sample{Histogram: &HistogramValue{}})},
			"only histogram samples",
		},
		{
			"histogram with an le label",
			[]Family{{Name: "kubepulse_x_seconds", Type: TypeHistogram, Samples: []Sample{
				{Labels: []Label{{Name: "le", Value: "1"}}, Histogram: &HistogramValue{}},
			}}},
			`label "le"`,
		},
		{
			"histogram with decreasing bounds",
			[]Family{{Name: "kubepulse_x_seconds", Type: TypeHistogram, Samples: []Sample{
				{Histogram: &HistogramValue{Buckets: []Bucket{{UpperBound: 1, Count: 1}, {UpperBound: 0.5, Count: 1}}, Count: 1}},
			}}},
			"bounds must increase",
		},
		{
			"histogram with non-cumulative counts",
			[]Family{{Name: "kubepulse_x_seconds", Type: TypeHistogram, Samples: []Sample{
				{Histogram: &HistogramValue{Buckets: []Bucket{{UpperBound: 1, Count: 2}, {UpperBound: 2, Count: 1}}, Count: 2}},
			}}},
			"counts be cumulative",
		},
		{
			"histogram with an infinite bound",
			[]Family{{Name: "kubepulse_x_seconds", Type: TypeHistogram, Samples: []Sample{
				{Histogram: &HistogramValue{Buckets: []Bucket{{UpperBound: math.Inf(1), Count: 1}}, Count: 1}},
			}}},
			"must be finite",
		},
		{
			"histogram bucket above the total",
			[]Family{{Name: "kubepulse_x_seconds", Type: TypeHistogram, Samples: []Sample{
				{Histogram: &HistogramValue{Buckets: []Bucket{{UpperBound: 1, Count: 3}}, Count: 2}},
			}}},
			"exceeds the total",
		},
		{"counter without _total", []Family{{Name: "kubepulse_x", Type: TypeCounter}}, "_total"},
		{"invalid help", []Family{{Name: "kubepulse_x", Type: TypeGauge, Help: "bad \xff"}}, "UTF-8"},
		{"empty label name", []Family{gauge("kubepulse_x", sample(Label{Name: "", Value: "v"}))}, "invalid label name"},
		{"reserved label name", []Family{gauge("kubepulse_x", sample(Label{Name: "__name__", Value: "v"}))}, "invalid label name"},
		{"label name with dash", []Family{gauge("kubepulse_x", sample(Label{Name: "a-b", Value: "v"}))}, "invalid label name"},
		{"label name with colon", []Family{gauge("kubepulse_x", sample(Label{Name: "a:b", Value: "v"}))}, "invalid label name"},
		{
			"label twice",
			[]Family{gauge("kubepulse_x", sample(Label{Name: "a", Value: "1"}, Label{Name: "a", Value: "2"}))},
			"appears twice",
		},
		{"invalid label value", []Family{gauge("kubepulse_x", sample(Label{Name: "a", Value: "\xff"}))}, "UTF-8"},
		{
			"duplicate series in any label order",
			[]Family{gauge("kubepulse_x",
				sample(Label{Name: "a", Value: "1"}, Label{Name: "b", Value: "2"}),
				sample(Label{Name: "b", Value: "2"}, Label{Name: "a", Value: "1"}),
			)},
			"duplicate label set",
		},
		{"duplicate family", []Family{gauge("kubepulse_x"), gauge("kubepulse_x")}, "declared twice"},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			var buf bytes.Buffer
			// A valid family first proves that nothing is written when a later one is invalid.
			families := append([]Family{gauge("kubepulse_ok", sample())}, tc.families...)
			err := WriteText(&buf, families)
			if err == nil {
				t.Fatalf("WriteText succeeded, want error containing %q", tc.wantErr)
			}
			if !strings.Contains(err.Error(), tc.wantErr) {
				t.Fatalf("error %q does not contain %q", err, tc.wantErr)
			}
			if buf.Len() != 0 {
				t.Fatalf("wrote %d bytes despite the error", buf.Len())
			}
		})
	}
}

func TestHandler(t *testing.T) {
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	t.Run("serves the exposition", func(t *testing.T) {
		h := Handler(goldenFamilies, logger)
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/metrics", nil))
		if rec.Code != http.StatusOK {
			t.Fatalf("status %d, want 200", rec.Code)
		}
		if got := rec.Header().Get("Content-Type"); got != ContentType {
			t.Fatalf("Content-Type %q, want %q", got, ContentType)
		}
		if rec.Body.String() != goldenText {
			t.Fatalf("body mismatch:\n%s", rec.Body.String())
		}
	})
	t.Run("answers 500 on an invalid family", func(t *testing.T) {
		h := Handler(func() []Family { return []Family{{Name: "bad name", Type: TypeGauge}} }, logger)
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/metrics", nil))
		if rec.Code != http.StatusInternalServerError {
			t.Fatalf("status %d, want 500", rec.Code)
		}
		if strings.Contains(rec.Body.String(), "bad name") {
			t.Fatalf("error body leaks details: %q", rec.Body.String())
		}
	})
}

func TestDescSample(t *testing.T) {
	d := Desc{Name: "kubepulse_x_total", Type: TypeCounter, Labels: []string{"node", "reason"}}
	got := d.Sample(2, "worker-1", "rate_cap")
	want := []Label{{Name: "node", Value: "worker-1"}, {Name: "reason", Value: "rate_cap"}}
	if got.Value != 2 || len(got.Labels) != 2 || got.Labels[0] != want[0] || got.Labels[1] != want[1] {
		t.Fatalf("Sample = %+v, want labels %+v and value 2", got, want)
	}
	assertPanics(t, "wrong arity", func() { d.Sample(1, "worker-1") })
	assertPanics(t, "not a build-info family", func() { BuildInfo(d, "v", "c") })

	var buf bytes.Buffer
	if err := WriteText(&buf, []Family{BuildInfo(AgentBuildInfo, "v0.1.0", "abc123")}); err != nil {
		t.Fatalf("WriteText: %v", err)
	}
	if want := `kubepulse_agent_build_info{version="v0.1.0",commit="abc123"} 1`; !strings.Contains(buf.String(), want+"\n") {
		t.Fatalf("build info exposition %q does not contain %q", buf.String(), want)
	}
	checkExposition(t, buf.String())
}

func assertPanics(t *testing.T, name string, f func()) {
	t.Helper()
	defer func() {
		if recover() == nil {
			t.Errorf("%s: did not panic", name)
		}
	}()
	f()
}

var (
	helpLine   = regexp.MustCompile(`^# HELP ([a-zA-Z_:][a-zA-Z0-9_:]*) .*$`)
	typeLine   = regexp.MustCompile(`^# TYPE ([a-zA-Z_:][a-zA-Z0-9_:]*) (counter|gauge|histogram|summary|untyped)$`)
	sampleLine = regexp.MustCompile(`^([a-zA-Z_:][a-zA-Z0-9_:]*)` +
		`(\{[a-zA-Z_][a-zA-Z0-9_]*="(?:[^"\\\n]|\\[\\"n])*"(?:,[a-zA-Z_][a-zA-Z0-9_]*="(?:[^"\\\n]|\\[\\"n])*")*\})?` +
		` (NaN|[+-]Inf|[-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)$`)
)

// checkExposition checks text against the line grammar of the text format, version 0.0.4:
// every line is a HELP, TYPE or sample line; each family has one TYPE line; and a family's
// samples follow its TYPE line without interleaving with other families. A histogram family's
// samples are its _bucket, _sum and _count series.
func checkExposition(t *testing.T, text string) {
	t.Helper()
	if !strings.HasSuffix(text, "\n") {
		t.Fatalf("exposition does not end with a newline")
	}
	typed := map[string]bool{}
	current, currentType := "", ""
	for i, line := range strings.Split(strings.TrimSuffix(text, "\n"), "\n") {
		switch {
		case helpLine.MatchString(line):
		case typeLine.MatchString(line):
			m := typeLine.FindStringSubmatch(line)
			name := m[1]
			if typed[name] {
				t.Errorf("line %d: second TYPE line for %s", i+1, name)
			}
			typed[name] = true
			current, currentType = name, m[2]
		case sampleLine.MatchString(line):
			name := sampleLine.FindStringSubmatch(line)[1]
			ok := name == current
			if currentType == "histogram" {
				ok = name == current+"_bucket" || name == current+"_sum" || name == current+"_count"
			}
			if !ok {
				t.Errorf("line %d: sample of %s outside its family (current %q)", i+1, name, current)
			}
		default:
			t.Errorf("line %d does not match the text format: %q", i+1, line)
		}
	}
}
