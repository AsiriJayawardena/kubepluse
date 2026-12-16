package logtpl

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	testingclock "k8s.io/utils/clock/testing"
)

const (
	logRoot = "/logs"
	logDir  = logRoot + "/payments_api-0_abc-123/api"
	logFile = logDir + "/0.log"
)

var t0 = time.Date(2026, 12, 16, 10, 0, 0, 0, time.UTC)

func cri(msgs ...string) string {
	var b strings.Builder
	for _, m := range msgs {
		b.WriteString("2026-12-16T10:00:00.000000000Z stdout F " + m + "\n")
	}
	return b.String()
}

func testConfig() Config {
	return Config{
		NodeName: "worker-1", Roots: []string{logRoot},
		MaxTemplatesPerContainer: 500, SimilarityThreshold: 0.5, Depth: 4,
		Redact: allClasses, MaxLinesPerSecond: 1000, MaxOpenFiles: 16,
		Logger: slog.New(slog.NewTextHandler(io.Discard, nil)),
	}
}

// newTestMiner returns a miner over an in-memory file system and a fake clock.
func newTestMiner(t *testing.T, mutate func(*Config)) (*Miner, *memFS, *testingclock.FakeClock) {
	t.Helper()
	cfg := testConfig()
	if mutate != nil {
		mutate(&cfg)
	}
	clk := testingclock.NewFakeClock(t0)
	cfg.Clock = clk
	m, err := New(cfg)
	if err != nil {
		t.Fatal(err)
	}
	mfs := newMemFS()
	m.fsys = mfs
	m.started.Store(true)
	return m, mfs, clk
}

// step scans and polls once, as Run does.
func step(m *Miner, clk *testingclock.FakeClock) {
	m.scan(clk.Now())
	m.poll()
}

func templateTexts(m *Miner) []string {
	var out []string
	for _, tr := range m.trees {
		for e := tr.lru.Front(); e != nil; e = e.Next() {
			c, _ := e.Value.(*cluster)
			out = append(out, c.text)
		}
	}
	return out
}

func TestParseCRI(t *testing.T) {
	tests := []struct {
		name    string
		in      string
		wantMsg string
		partial bool
		bad     bool
	}{
		{name: "full", in: "2026-12-16T10:00:00.123456789Z stdout F hello world", wantMsg: "hello world"},
		{name: "partial", in: "2026-12-16T10:00:00.123456789Z stderr P half a", wantMsg: "half a", partial: true},
		{name: "tag with suffix", in: "2026-12-16T10:00:00.123456789Z stdout F:x msg", wantMsg: "msg"},
		{name: "empty message", in: "2026-12-16T10:00:00.123456789Z stdout F", wantMsg: ""},
		{name: "crlf", in: "2026-12-16T10:00:00.123456789Z stdout F hi\r", wantMsg: "hi"},
		{name: "offset timestamp", in: "2026-12-16T10:00:00.1+01:00 stdout F x", wantMsg: "x"},
		{name: "docker json", in: `{"log":"x\n","stream":"stdout","time":"2026-12-16T10:00:00Z"}`, bad: true},
		{name: "bad stream", in: "2026-12-16T10:00:00.123456789Z other F x", bad: true},
		{name: "bad tag", in: "2026-12-16T10:00:00.123456789Z stdout X x", bad: true},
		{name: "short", in: "hello", bad: true},
		{name: "empty", in: "", bad: true},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got, err := parseCRI([]byte(tc.in))
			if tc.bad {
				if err == nil {
					t.Fatalf("parsed %q", tc.in)
				}
				return
			}
			if err != nil || string(got.message) != tc.wantMsg || got.partial != tc.partial {
				t.Errorf("parseCRI = %q partial=%v err=%v, want %q partial=%v", got.message, got.partial, err, tc.wantMsg, tc.partial)
			}
		})
	}
}

func TestDetectLevel(t *testing.T) {
	tests := []struct {
		msg  string
		want level
	}{
		{`{"level":"error","msg":"x"}`, levelError},
		{`{"ts":1,"severity":"WARNING","msg":"x"}`, levelWarn},
		{`{"level":"fatal"}`, levelError},
		{`{"level":"debug"}`, levelInfo},
		{`{"level":50,"msg":"pino"}`, levelError},
		{`{"level":30,"msg":"pino"}`, levelInfo},
		{`{"level":40}`, levelWarn},
		{`{"level":"weird","msg":"x"}`, levelUnknown},
		{`ts=2026 level=warn msg="x"`, levelWarn},
		{`lvl=ERROR caller=a.go`, levelError},
		{`E1216 10:11:12.123456       1 main.go:42] boom`, levelError},
		{`W1216 10:11:12.123456       1 main.go:42] hmm`, levelWarn},
		{`I1216 10:11:12.123456       1 main.go:42] ok`, levelInfo},
		{`2026-12-16 ERROR failed to connect`, levelError},
		{`[WARN] disk almost full`, levelWarn},
		{`[error] upstream timed out`, levelError},
		{`INFO started`, levelInfo},
		{`no error found here at all, everything is fine and this line is long enough to push the word past the head ........................ ERROR`, levelUnknown},
		{`plain message`, levelUnknown},
		{``, levelUnknown},
	}
	for _, tc := range tests {
		if got := detectLevel(tc.msg); got != tc.want {
			t.Errorf("detectLevel(%q) = %s, want %s", tc.msg, got, tc.want)
		}
	}
}

// corpus is a small labelled set: lines of the same event must share a template, lines of
// different events must not.
var corpus = []struct {
	event string
	line  string
}{
	{"connect", "connection to 10.0.0.1:5432 failed after 3 retries"},
	{"connect", "connection to 10.0.0.2:5432 failed after 7 retries"},
	{"connect", "connection to 10.9.9.9:5432 failed after 1 retries"},
	{"started", "server started on port 8080"},
	{"started", "server started on port 9090"},
	{"login", "user alice logged in from 10.1.1.1"},
	{"login", "user bob logged in from 10.2.2.2"},
	{"login", "user carol logged in from 10.3.3.3"},
	{"oom", "container web-1 killed: out of memory"},
	{"oom", "container web-2 killed: out of memory"},
	{"disk", "write error on device sda1: no space left"},
	{"disk", "write error on device sdb2: no space left"},
}

func TestDrainClustersLabelledCorpus(t *testing.T) {
	m, _, _ := newTestMiner(t, nil)
	byEvent := map[string]string{}
	for _, c := range corpus {
		m.Mine("payments", "api", c.line, t0)
		tokens := tokenize(m.masker.Mask(c.line))
		cl := m.trees[treeKey{"payments", "api"}].search(tokens)
		if cl == nil {
			t.Fatalf("no template for %q", c.line)
		}
		if prev, ok := byEvent[c.event]; ok && prev != cl.id {
			t.Errorf("event %s split over templates: %q", c.event, c.line)
		}
		byEvent[c.event] = cl.id
	}
	seen := map[string]string{}
	for ev, id := range byEvent {
		if other, dup := seen[id]; dup {
			t.Errorf("events %s and %s share template %s", ev, other, id)
		}
		seen[id] = ev
	}
	if got, want := len(m.trees[treeKey{"payments", "api"}].byID), 5; got != want {
		t.Errorf("%d templates, want %d: %v", got, want, templateTexts(m))
	}
}

func TestDrainTemplateGeneralises(t *testing.T) {
	tr := newTree("ns", "c", 4, 0.5, 10, &budget{max: 100})
	tr.add(tokenize("user alice logged in"), t0, levelInfo)
	c, created := tr.add(tokenize("user bob logged in"), t0, levelInfo)
	if created || c.text != "user <*> logged in" || c.size != 2 {
		t.Fatalf("got %q created=%v size=%d", c.text, created, c.size)
	}
}

func TestTemplateIDIsStable(t *testing.T) {
	id := templateID("ns", "c", "user alice logged in", 0)
	if len(id) != idHexLen || id != templateID("ns", "c", "user alice logged in", 0) {
		t.Fatalf("unstable or wrong-length id %q", id)
	}
	if id == templateID("ns2", "c", "user alice logged in", 0) || id == templateID("ns", "c2", "user alice logged in", 0) {
		t.Error("namespace and container must change the id")
	}
	tr := newTree("ns", "c", 4, 0.5, 10, &budget{max: 100})
	c, _ := tr.add(tokenize("user alice logged in"), t0, levelInfo)
	first := c.id
	tr.add(tokenize("user bob logged in"), t0, levelInfo) // generalises the text
	if c.id != first || first != id {
		t.Errorf("id changed on generalisation: %s -> %s (want %s)", first, c.id, id)
	}
}

func TestLRUCapPerContainer(t *testing.T) {
	m, _, _ := newTestMiner(t, func(c *Config) { c.MaxTemplatesPerContainer = 3 })
	for i := 0; i < 10; i++ {
		// Distinct word counts keep the lines in distinct templates.
		m.Mine("ns", "c", strings.Repeat("word ", i+1), t0)
	}
	tr := m.trees[treeKey{"ns", "c"}]
	if tr.lru.Len() != 3 || len(tr.byID) != 3 || m.budget.total != 3 {
		t.Fatalf("lru=%d ids=%d budget=%d, want 3", tr.lru.Len(), len(tr.byID), m.budget.total)
	}
	if tr.newTotal != 10 {
		t.Errorf("newTotal = %d, want 10 (evicted templates were still created)", tr.newTotal)
	}
	// The three most recent survive.
	for _, want := range []int{8, 9, 10} {
		if tr.search(tokenize(strings.Repeat("word ", want))) == nil {
			t.Errorf("template with %d words was evicted", want)
		}
	}
	// Series of evicted templates disappear from the metric.
	fam := m.Families()[0]
	if len(fam.Samples) != 3 {
		t.Errorf("%d event series, want 3", len(fam.Samples))
	}
}

func TestLRUKeepsRecentlyUsed(t *testing.T) {
	m, _, _ := newTestMiner(t, func(c *Config) { c.MaxTemplatesPerContainer = 2 })
	m.Mine("ns", "c", "alpha one", t0)
	m.Mine("ns", "c", "beta one two", t0)
	m.Mine("ns", "c", "alpha one", t0) // touch the first
	m.Mine("ns", "c", "gamma one two three", t0)
	tr := m.trees[treeKey{"ns", "c"}]
	if tr.search([]string{"alpha", "one"}) == nil || tr.search([]string{"beta", "one", "two"}) != nil {
		t.Errorf("wrong template evicted: %v", templateTexts(m))
	}
}

func TestNodeWideTemplateCap(t *testing.T) {
	m, _, _ := newTestMiner(t, nil)
	m.budget.max = 5
	for _, ns := range []string{"a", "b", "c"} {
		for i := 0; i < 4; i++ {
			m.Mine(ns, "c", strings.Repeat("w ", i+1), t0)
		}
	}
	if m.budget.total > 5 {
		t.Errorf("budget total %d exceeds 5", m.budget.total)
	}
}

func TestTreeCap(t *testing.T) {
	m, _, _ := newTestMiner(t, nil)
	for i := 0; i < MaxTrees+5; i++ {
		m.Mine(fmt.Sprintf("ns%d", i), "c", "hello world", t0.Add(time.Duration(i)*time.Second))
	}
	if len(m.trees) != MaxTrees {
		t.Errorf("%d trees, want %d", len(m.trees), MaxTrees)
	}
	if _, ok := m.trees[treeKey{"ns0", "c"}]; ok {
		t.Error("the least recently active tree was kept")
	}
}

func TestMinerNeverStoresRawValues(t *testing.T) {
	m, _, _ := newTestMiner(t, nil)
	for _, s := range secrets {
		m.Mine("ns", "c", s.line, t0)
	}
	for _, text := range templateTexts(m) {
		for _, s := range secrets {
			if strings.Contains(text, s.secret) {
				t.Errorf("template %q contains %q", text, s.secret)
			}
		}
	}
	var b strings.Builder
	for _, f := range m.Families() {
		for _, s := range f.Samples {
			for _, l := range s.Labels {
				if l.Name == "node" { // the node's own name is the agent's label, not log content
					continue
				}
				b.WriteString(l.Value + "\n")
			}
		}
	}
	for _, s := range secrets {
		if strings.Contains(b.String(), s.secret) {
			t.Errorf("a metric label contains %q", s.secret)
		}
	}
}

func TestTailStartsAtEndAndReadsNewLines(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, cri("old line one", "old line two"))
	step(m, clk)
	if len(m.trees) != 0 {
		t.Fatalf("history was replayed: %v", templateTexts(m))
	}
	mfs.appendTo(logFile, cri("new line a b"))
	step(m, clk)
	if got := templateTexts(m); len(got) != 1 || got[0] != "new line a b" {
		t.Errorf("templates = %v", got)
	}
	tr := m.trees[treeKey{"payments", "api"}]
	if tr == nil {
		t.Fatal("no tree for payments/api")
	}
}

func TestTailJoinsPartialLines(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, "")
	step(m, clk)
	mfs.appendTo(logFile, "2026-12-16T10:00:00Z stdout P joined ")
	step(m, clk)
	mfs.appendTo(logFile, "\n2026-12-16T10:00:00Z stdout P across ")
	mfs.appendTo(logFile, "\n2026-12-16T10:00:00Z stdout F lines\n")
	step(m, clk)
	if got := templateTexts(m); len(got) != 1 || got[0] != "joined across lines" {
		t.Errorf("templates = %v", got)
	}
}

func TestTailRotation(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, "")
	step(m, clk)
	mfs.appendTo(logFile, cri("before rotation aa"))
	// The kubelet renames the file, then creates a new one with the same name.
	mfs.appendTo(logFile, cri("tail of old file bb cc"))
	mfs.rename(logFile, logDir+"/0.log.20261216-100000")
	mfs.create(logFile, cri("first line of new file dd ee ff"))
	step(m, clk)
	want := map[string]bool{
		"before rotation aa": true, "tail of old file bb cc": true, "first line of new file dd ee ff": true,
	}
	got := templateTexts(m)
	if len(got) != len(want) {
		t.Fatalf("templates = %v, want %v", got, want)
	}
	for _, g := range got {
		if !want[g] {
			t.Errorf("unexpected template %q", g)
		}
	}
}

func TestTailTruncation(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, "")
	step(m, clk)
	mfs.appendTo(logFile, cri("a long first line of text here"))
	step(m, clk)
	mfs.truncate(logFile)
	mfs.appendTo(logFile, cri("short new text"))
	step(m, clk)
	got := templateTexts(m)
	if len(got) != 2 {
		t.Errorf("templates = %v, want the line before and after truncation", got)
	}
}

func TestTailContainerRestartSwitchesFile(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, "")
	step(m, clk)
	mfs.appendTo(logFile, cri("last words of the old container"))
	mfs.create(logDir+"/1.log", cri("hello from the new container"))
	step(m, clk)
	if got := templateTexts(m); len(got) != 2 {
		t.Errorf("templates = %v", got)
	}
}

func TestTailYoungFileIsReadFromStart(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	step(m, clk) // the first scan finds nothing
	mfs.create(logFile, cri("written before we looked"))
	step(m, clk)
	if got := templateTexts(m); len(got) != 1 {
		t.Errorf("templates = %v", got)
	}
}

func TestTailSkipsFragmentAtStart(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, cri("complete")+"2026-12-16T10:00:00Z stdout F half writ")
	step(m, clk)
	mfs.appendTo(logFile, "ten line\n"+cri("fresh one two three"))
	step(m, clk)
	if got := templateTexts(m); len(got) != 1 || got[0] != "fresh one two three" {
		t.Errorf("templates = %v", got)
	}
}

func TestParseErrorsAreCounted(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, "")
	step(m, clk)
	mfs.appendTo(logFile, "not a cri line\n"+`{"log":"docker format"}`+"\n"+cri("fine line here"))
	step(m, clk)
	if m.droppedParse.Load() != 2 {
		t.Errorf("parse errors = %d, want 2", m.droppedParse.Load())
	}
	if len(templateTexts(m)) != 1 {
		t.Errorf("templates = %v", templateTexts(m))
	}
}

func TestRateCapDropsAndCounts(t *testing.T) {
	m, mfs, clk := newTestMiner(t, func(c *Config) { c.MaxLinesPerSecond = 10 })
	mfs.create(logFile, "")
	step(m, clk)
	var lines []string
	for i := 0; i < 50; i++ {
		lines = append(lines, "burst line number")
	}
	mfs.appendTo(logFile, cri(lines...))
	step(m, clk)
	tr := m.trees[treeKey{"payments", "api"}]
	var mined uint64
	for _, c := range tr.byID {
		mined += c.size
	}
	if mined != 10 || m.droppedRate.Load() != 40 {
		t.Errorf("mined %d, dropped %d; want 10 and 40", mined, m.droppedRate.Load())
	}
	// A second later the bucket has refilled.
	clk.Step(time.Second)
	mfs.appendTo(logFile, cri(lines[:5]...))
	step(m, clk)
	if m.droppedRate.Load() != 40 {
		t.Errorf("dropped %d after the refill, want 40", m.droppedRate.Load())
	}
	var dropped float64
	for _, s := range m.Families()[2].Samples {
		if s.Labels[1].Value == DropRateCap {
			dropped = s.Value
		}
	}
	if dropped != 40 {
		t.Errorf("metric = %v, want 40", dropped)
	}
}

func TestOpenFileCap(t *testing.T) {
	m, mfs, clk := newTestMiner(t, func(c *Config) { c.MaxOpenFiles = 2 })
	for _, c := range []string{"a", "b", "c", "d"} {
		mfs.create(logRoot+"/ns_pod_abc/"+c+"/0.log", "")
	}
	step(m, clk)
	if len(m.tailers) != 2 {
		t.Errorf("%d files open, want 2", len(m.tailers))
	}
}

func TestSymlinksAreNeverFollowed(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logRoot+"/evil_pod_abc/c/target", cri("secret"))
	mfs.symlink(logRoot + "/evil_pod_abc/c/0.log")
	mfs.create(logRoot+"/linkns_pod_abc/c/0.log", "")
	mfs.symlink(logRoot + "/linkns_pod_abc")
	mfs.create(logRoot+"/not-a-pod-dir/c/0.log", "")
	mfs.create(logRoot+"/ns_pod_abc/Bad_Container/0.log", "")
	step(m, clk)
	if len(m.tailers) != 0 {
		t.Errorf("tailing %v, want nothing", m.order)
	}
}

func TestRotatedAndCompressedFilesAreIgnored(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logDir+"/0.log.20261216-100000", "")
	mfs.create(logDir+"/0.log.gz", "")
	mfs.create(logDir+"/x.log", "")
	step(m, clk)
	if len(m.tailers) != 0 {
		t.Errorf("tailing %v", m.order)
	}
}

func TestSummaryAndErrorRate(t *testing.T) {
	m, _, clk := newTestMiner(t, nil)
	for i := 0; i < 8; i++ {
		m.Mine("ns", "c", "INFO all fine here", clk.Now())
	}
	m.Mine("ns", "c", "ERROR the disk broke", clk.Now())
	m.Mine("ns", "c", "ERROR the disk broke", clk.Now())
	s := m.Summary()
	if s.NewTemplates5m != 2 || len(s.Templates) != 2 {
		t.Fatalf("summary = %+v", s)
	}
	if s.ErrorRate5m != 0.2 {
		t.Errorf("error rate = %v, want 0.2", s.ErrorRate5m)
	}
	if s.Templates[0].Level != "error" || s.Templates[0].Count != 2 || s.Templates[0].Namespace != "ns" {
		t.Errorf("newest template = %+v", s.Templates[0])
	}
	clk.Step(6 * time.Minute)
	s = m.Summary()
	if s.NewTemplates5m != 0 || len(s.Templates) != 0 || s.ErrorRate5m != 0 {
		t.Errorf("after 6 minutes: %+v", s)
	}
}

func TestSummaryCapsTemplatesAtFifty(t *testing.T) {
	m, _, clk := newTestMiner(t, nil)
	for i := 0; i < 120; i++ {
		m.Mine("ns", "c", strings.Repeat("w ", i+1), clk.Now())
	}
	s := m.Summary()
	if len(s.Templates) != MaxReportTemplates {
		t.Errorf("%d templates, want %d", len(s.Templates), MaxReportTemplates)
	}
	if s.NewTemplates5m != 120 {
		t.Errorf("newTemplates5m = %d, want the true count 120", s.NewTemplates5m)
	}
	if len(s.Templates[0].Text) <= len(s.Templates[49].Text) {
		t.Error("templates are not newest first")
	}
}

func TestSummaryNilBeforeFirstScan(t *testing.T) {
	m, _, _ := newTestMiner(t, nil)
	m.started.Store(false)
	if m.Summary() != nil || m.Families() != nil {
		t.Error("summary and families must be empty before the first scan")
	}
}

func TestPersistenceRoundTrip(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "drain")
	m1, _, clk := newTestMiner(t, func(c *Config) { c.StateDir = dir })
	for _, c := range corpus {
		m1.Mine("payments", "api", c.line, clk.Now())
	}
	ids := map[string]string{}
	for id, c := range m1.trees[treeKey{"payments", "api"}].byID {
		ids[id] = c.text
	}
	m1.saveState(true)

	entries, err := os.ReadDir(dir)
	if err != nil || len(entries) != 1 {
		t.Fatalf("state dir: %v %v", entries, err)
	}
	raw, _ := os.ReadFile(filepath.Join(dir, entries[0].Name())) //nolint:gosec // G304: a temp dir
	for _, c := range corpus {
		if strings.Contains(string(raw), "10.0.0.1") || strings.Contains(string(raw), c.line) {
			t.Fatalf("state file holds a raw line: %s", raw)
		}
	}

	m2, _, _ := newTestMiner(t, func(c *Config) { c.StateDir = dir })
	m2.loadState()
	tr := m2.trees[treeKey{"payments", "api"}]
	if tr == nil || len(tr.byID) != len(ids) {
		t.Fatalf("restored %v, want %d templates", tr, len(ids))
	}
	for id, text := range ids {
		if c := tr.byID[id]; c == nil || c.text != text {
			t.Errorf("template %s lost or changed", id)
		}
	}
	if tr.newTotal != 0 {
		t.Errorf("restored templates counted as new: %d", tr.newTotal)
	}
	if s := m2.Summary(); s.NewTemplates5m != 0 {
		t.Errorf("restored templates reported as new: %d", s.NewTemplates5m)
	}
	// A line of a known event matches the restored template and keeps its id.
	before := len(tr.byID)
	m2.Mine("payments", "api", "server started on port 7070", clk.Now())
	if len(tr.byID) != before {
		t.Error("a known event created a new template after the restart")
	}
	// The same first text gets the same id after eviction and recreation.
	m3, _, _ := newTestMiner(t, nil)
	m3.Mine("payments", "api", "connection to 10.0.0.1:5432 failed after 3 retries", clk.Now())
	for id := range m3.trees[treeKey{"payments", "api"}].byID {
		if _, ok := ids[id]; !ok {
			t.Errorf("id %s differs from the one before the restart", id)
		}
	}
}

func TestPersistenceIgnoresBadFilesAndLeavesNoTemp(t *testing.T) {
	dir := t.TempDir()
	m, _, _ := newTestMiner(t, func(c *Config) { c.StateDir = dir })
	_ = os.WriteFile(filepath.Join(dir, "garbage.json"), []byte("{not json"), 0o600)
	_ = os.WriteFile(filepath.Join(dir, tmpPrefix+"123"), []byte("x"), 0o600)
	// A well-formed file under the wrong name must not be trusted.
	good := stateFile{Version: stateVersion, Namespace: "a", Container: "b", LastActive: t0}
	_ = os.WriteFile(filepath.Join(dir, "0000000000000000.json"), mustJSON(t, good), 0o600)
	m.loadState()
	if len(m.trees) != 0 {
		t.Errorf("loaded %d trees from bad files", len(m.trees))
	}
	left, _ := os.ReadDir(dir)
	if len(left) != 0 {
		t.Errorf("bad files not removed: %v", left)
	}
	m.Mine("ns", "c", "hello there world", t0)
	m.saveState(false)
	left, _ = os.ReadDir(dir)
	for _, e := range left {
		if strings.HasPrefix(e.Name(), tmpPrefix) {
			t.Errorf("temporary file left behind: %s", e.Name())
		}
	}
	if len(left) != 1 {
		t.Errorf("state files = %v, want one", left)
	}
}

func TestPersistenceUnwritableDirKeepsWorking(t *testing.T) {
	file := filepath.Join(t.TempDir(), "afile")
	_ = os.WriteFile(file, nil, 0o600)
	m, _, _ := newTestMiner(t, func(c *Config) { c.StateDir = filepath.Join(file, "drain") })
	m.Mine("ns", "c", "hello there world", t0)
	m.saveState(false) // must not panic
	if len(templateTexts(m)) != 1 {
		t.Error("mining stopped after a save failure")
	}
	if !m.trees[treeKey{"ns", "c"}].dirty {
		t.Error("a failed save must be retried")
	}
}

func TestIdleTreeIsDeleted(t *testing.T) {
	dir := t.TempDir()
	m, _, clk := newTestMiner(t, func(c *Config) { c.StateDir = dir })
	m.Mine("ns", "c", "hello there world", clk.Now())
	m.saveState(false)
	clk.Step(TreeIdleLimit + time.Hour)
	m.saveState(false)
	left, _ := os.ReadDir(dir)
	if len(m.trees) != 0 || len(left) != 0 || m.budget.total != 0 {
		t.Errorf("trees=%d files=%d budget=%d", len(m.trees), len(left), m.budget.total)
	}
}

// TestRunAgainAfterPanic checks that a second Run (the supervisor's restart) keeps the trees and
// reopens the files.
func TestRunAgainAfterPanic(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, "")
	polls := 0
	m.cfg.OnPoll = func() {
		polls++
		if polls == 2 {
			panic("boom")
		}
	}
	runOnce := func(ctx context.Context) (panicked bool) {
		defer func() { panicked = recover() != nil }()
		m.Run(ctx)
		return false
	}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan bool)
	go func() { done <- runOnce(ctx) }()
	for clk.HasWaiters() == false {
		time.Sleep(time.Millisecond)
	}
	mfs.appendTo(logFile, cri("line before the panic one"))
	clk.Step(time.Second)
	if !<-done {
		t.Fatal("the first run did not panic")
	}
	if len(m.tailers) != 0 {
		// closeAll runs in a defer, so files are released even on a panic.
		t.Errorf("%d tailers left open after the panic", len(m.tailers))
	}
	ctx2, cancel2 := context.WithCancel(context.Background())
	m.cfg.OnPoll = nil
	go func() { done <- runOnce(ctx2) }()
	for clk.HasWaiters() == false {
		time.Sleep(time.Millisecond)
	}
	cancel()
	cancel2()
	clk.Step(time.Second)
	if <-done {
		t.Error("the second run panicked")
	}
}

func mustJSON(t *testing.T, v any) []byte {
	t.Helper()
	b, err := jsonMarshal(v)
	if err != nil {
		t.Fatal(err)
	}
	return b
}

func TestNewRejectsBadConfig(t *testing.T) {
	for name, mut := range map[string]func(*Config){
		"no roots":  func(c *Config) { c.Roots = nil },
		"depth":     func(c *Config) { c.Depth = 2 },
		"threshold": func(c *Config) { c.SimilarityThreshold = 0 },
		"templates": func(c *Config) { c.MaxTemplatesPerContainer = 0 },
		"rate":      func(c *Config) { c.MaxLinesPerSecond = 0 },
	} {
		cfg := testConfig()
		mut(&cfg)
		if _, err := New(cfg); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
}

// BenchmarkMine measures the whole per-line cost (level, mask, tokenize, Drain) on realistic
// lines. At 1,000 lines per second (the default cap) the CPU share is 1000 x ns/op / 1e9.
func BenchmarkMine(b *testing.B) {
	cfg := testConfig()
	m, err := New(cfg)
	if err != nil {
		b.Fatal(err)
	}
	lines := benchLines()
	b.ReportAllocs()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		m.Mine("ns", "c", lines[i%len(lines)], t0)
	}
}

func jsonMarshal(v any) ([]byte, error) { return json.Marshal(v) }
