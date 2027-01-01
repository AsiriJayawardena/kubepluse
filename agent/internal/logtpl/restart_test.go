package logtpl

import (
	"fmt"
	"strings"
	"testing"
	"time"
)

// crash writes lines to the container's current log and then starts its next one, as the kubelet
// does when a container restarts.
func crash(mfs *memFS, n int, lines ...string) {
	mfs.appendTo(fmt.Sprintf("%s/%d.log", logDir, n), cri(lines...))
	mfs.create(fmt.Sprintf("%s/%d.log", logDir, n+1), cri("starting"))
}

func lineTexts(r Restart) []string {
	out := make([]string, len(r.Lines))
	for i, l := range r.Lines {
		out[i] = l.Text
	}
	return out
}

func wantLines(t *testing.T, r Restart, want ...string) {
	t.Helper()
	got := lineTexts(r)
	if strings.Join(got, "\n") != strings.Join(want, "\n") {
		t.Errorf("lines = %q, want %q", got, want)
	}
}

func TestRestartKeepsTheLastPatterns(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, "")
	step(m, clk)
	crash(mfs, 0, "reading the configuration", "connecting to the database",
		"ERROR password authentication failed for user app", "giving up")
	step(m, clk)

	got := m.Summary().BeforeRestart
	if len(got) != 1 {
		t.Fatalf("%d restarts, want 1: %+v", len(got), got)
	}
	r := got[0]
	if r.Namespace != "payments" || r.Pod != "api-0" || r.Container != "api" || !r.At.Equal(clk.Now()) {
		t.Errorf("restart = %+v", r)
	}
	wantLines(t, r, "connecting to the database", "ERROR password authentication failed for user app", "giving up")
	if r.Lines[1].Level != "error" || r.Lines[0].Level != "unknown" {
		t.Errorf("levels = %+v", r.Lines)
	}
}

func TestRestartKeepsTheErrorAboveAStackTrace(t *testing.T) {
	tests := map[string]struct {
		log  []string
		want []string
	}{
		"go": {
			log: []string{
				"listening", "panic: no such table: orders", "goroutine 1 [running]:", "main.main()",
				"\t/app/main.go:17 +0x1d", "exit status 2",
			},
			want: []string{"panic: no such table: orders", "main.main()", "exit status <NUM>"},
		},
		"java": {
			log: []string{
				"Exception in thread main java.lang.IllegalStateException: no licence", "\tat com.example.App.start(App.java:10)",
				"\tat com.example.App.main(App.java:5)",
			},
			want: []string{"Exception in thread main java.lang.IllegalStateException: no licence"},
		},
		"an error long before the end is still named": {
			log:  []string{"failed to open the data directory", "one", "two words", "three more words"},
			want: []string{"failed to open the data directory", "two words", "three more words"},
		},
		"no error at all": {
			log:  []string{"one", "two words", "three more words", "and then four words"},
			want: []string{"two words", "three more words", "and then four words"},
		},
	}
	for name, tc := range tests {
		t.Run(name, func(t *testing.T) {
			m, mfs, clk := newTestMiner(t, func(c *Config) { c.Redact = []string{classNumbers} })
			mfs.create(logFile, "")
			step(m, clk)
			crash(mfs, 0, tc.log...)
			step(m, clk)
			got := m.Summary().BeforeRestart
			if len(got) != 1 {
				t.Fatalf("restarts = %+v", got)
			}
			wantLines(t, got[0], tc.want...)
		})
	}
}

func TestRestartTextIsMasked(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, "")
	step(m, clk)
	crash(mfs, 0, "ERROR login with password=Hunter2secret at 10.1.2.3 refused for jane@example.com")
	step(m, clk)
	got := m.Summary().BeforeRestart
	if len(got) != 1 || len(got[0].Lines) != 1 {
		t.Fatalf("restarts = %+v", got)
	}
	for _, raw := range []string{"Hunter2", "10.1.2.3", "jane", "example.com"} {
		if strings.Contains(got[0].Lines[0].Text, raw) {
			t.Errorf("%q is in the report: %q", raw, got[0].Lines[0].Text)
		}
	}
}

func TestRestartRepeatedLineCountsOnce(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, "")
	step(m, clk)
	crash(mfs, 0, "waiting for the queue", "retrying the same call", "retrying the same call", "retrying the same call")
	step(m, clk)
	wantLines(t, m.Summary().BeforeRestart[0], "waiting for the queue", "retrying the same call")
}

func TestRestartNewestReplacesTheOlderOne(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, "")
	step(m, clk)
	crash(mfs, 0, "the first reason")
	step(m, clk)
	clk.Step(time.Minute)
	crash(mfs, 1, "ERROR the second reason")
	step(m, clk)
	got := m.Summary().BeforeRestart
	if len(got) != 1 || !got[0].At.Equal(clk.Now()) {
		t.Fatalf("restarts = %+v", got)
	}
	wantLines(t, got[0], "starting", "ERROR the second reason")
}

func TestRestartIsForgottenAfterHalfAnHour(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, "")
	step(m, clk)
	crash(mfs, 0, "the reason")
	step(m, clk)
	clk.Step(29 * time.Minute)
	if got := m.Summary().BeforeRestart; len(got) != 1 {
		t.Errorf("after 29 minutes: %+v", got)
	}
	clk.Step(2 * time.Minute)
	if got := m.Summary().BeforeRestart; len(got) != 0 {
		t.Errorf("after 31 minutes: %+v", got)
	}
}

func TestNoRestartNothingReported(t *testing.T) {
	m, mfs, clk := newTestMiner(t, nil)
	mfs.create(logFile, cri("an old line from before the agent"))
	step(m, clk)
	mfs.appendTo(logFile, cri("one", "two words"))
	step(m, clk)
	mfs.rename(logFile, logFile+".20261216-100000") // rotation is not a restart
	mfs.create(logFile, cri("three more words"))
	step(m, clk)
	if got := m.Summary().BeforeRestart; len(got) != 0 {
		t.Errorf("restarts = %+v", got)
	}
	// Nothing was read before this restart, so there is nothing to say about it.
	m2, mfs2, clk2 := newTestMiner(t, nil)
	mfs2.create(logFile, "")
	step(m2, clk2)
	mfs2.create(logDir+"/1.log", "")
	step(m2, clk2)
	if got := m2.Summary().BeforeRestart; len(got) != 0 {
		t.Errorf("restarts without lines = %+v", got)
	}
}

func TestRestartListIsBounded(t *testing.T) {
	m, mfs, clk := newTestMiner(t, func(c *Config) { c.MaxOpenFiles = 500 })
	dir := func(i int) string { return fmt.Sprintf("%s/payments_api-%d_abc-%d/api", logRoot, i, i) }
	for i := range 150 {
		mfs.create(dir(i)+"/0.log", "")
	}
	step(m, clk)
	for i := range 150 {
		clk.Step(time.Second)
		mfs.appendTo(dir(i)+"/0.log", cri(strings.Repeat("long ", 200)+"end"))
		mfs.create(dir(i)+"/1.log", "")
		step(m, clk)
	}
	got := m.Summary().BeforeRestart
	if len(got) != MaxReportRestarts {
		t.Fatalf("%d restarts, want %d", len(got), MaxReportRestarts)
	}
	if got[0].Pod != "api-149" {
		t.Errorf("first is %s, want the newest", got[0].Pod)
	}
	if n := len([]rune(got[0].Lines[0].Text)); n != MaxRestartTextRunes {
		t.Errorf("text has %d characters, want %d", n, MaxRestartTextRunes)
	}
	if len(m.restarts) > maxRestarts {
		t.Errorf("%d restarts are kept, want at most %d", len(m.restarts), maxRestarts)
	}
}
