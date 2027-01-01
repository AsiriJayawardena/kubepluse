package logtpl

import (
	"slices"
	"strconv"
	"strings"
	"time"
)

// Limits of the list of restarts (docs/specs/agent-protocol.md, "Before a restart").
const (
	// MaxReportRestarts is the most restarts one report carries; the CRD enforces it too.
	MaxReportRestarts = 20
	// MaxRestartTextRunes is the longest pattern text in that list.
	MaxRestartTextRunes = 256

	lastPatterns  = 3   // patterns kept of a log file
	maxRestarts   = 100 // restarts remembered, one for each container
	restartWindow = 30 * time.Minute
)

// Line is one masked pattern of a log, with the level of the line that matched it.
type Line struct {
	Level string
	Text  string
}

// Restart is what a container logged last before it restarted: at most three patterns in the order
// of the log, the newest one that names an error among them. Raw lines are never kept.
type Restart struct {
	Namespace string
	Pod       string
	Container string
	// At is when the agent saw the new log file.
	At    time.Time
	Lines []Line
}

// lastWords collects the last patterns of the file that a tailer reads.
type lastWords struct {
	last    []Line // distinct, oldest first
	telling *Line  // the newest pattern that names an error
}

// tellingWords mark a line that says why, in logs that carry no level. They are matched without
// regard to case and inside words, so "KeyError" and "IllegalStateException" count.
var tellingWords = []string{"error", "exception", "panic", "fatal", "failed", "traceback"}

// add notes one line. An indented line belongs to the line above it (a stack trace), so it says
// little by itself and would push the reason out.
func (w *lastWords) add(indented bool, text string, lvl level) {
	if indented {
		return
	}
	line := Line{Level: lvl.String(), Text: text}
	w.last = slices.DeleteFunc(w.last, func(l Line) bool { return l.Text == text })
	w.last = append(w.last, line)
	if len(w.last) > lastPatterns {
		w.last = slices.Delete(w.last, 0, len(w.last)-lastPatterns)
	}
	if lvl == levelError || containsAny(strings.ToLower(text), tellingWords) {
		w.telling = &line
	}
}

// lines returns the patterns to keep: the last ones, and in place of the oldest of them the newest
// that names an error when it stands further up.
func (w *lastWords) lines() []Line {
	out := slices.Clone(w.last)
	if w.telling == nil || slices.ContainsFunc(out, func(l Line) bool { return l.Text == w.telling.Text }) {
		return out
	}
	if len(out) == lastPatterns {
		out = out[1:]
	}
	return slices.Insert(out, 0, *w.telling)
}

// indented reports whether a raw message starts with white space.
func indented(msg []byte) bool { return len(msg) > 0 && (msg[0] == ' ' || msg[0] == '\t') }

// laterLog reports whether the kubelet wrote the log file next after the file old: the number in the
// name counts the restarts.
func laterLog(old, next string) bool {
	a, errA := strconv.Atoi(strings.TrimSuffix(old, ".log"))
	b, errB := strconv.Atoi(strings.TrimSuffix(next, ".log"))
	return errA == nil && errB == nil && b > a
}

// restarted remembers the last patterns of a container that has a new log file. It keeps the newest
// restart of each container.
func (m *Miner) restarted(t *tailer, now time.Time) {
	lines := t.words.lines()
	t.words = lastWords{}
	if len(lines) == 0 {
		return
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	m.restarts = slices.DeleteFunc(m.restarts, func(r Restart) bool {
		return r.Namespace == t.namespace && r.Pod == t.pod && r.Container == t.container
	})
	m.restarts = append(m.restarts, Restart{
		Namespace: t.namespace, Pod: t.pod, Container: t.container, At: now, Lines: lines,
	})
	if len(m.restarts) > maxRestarts {
		m.restarts = slices.Delete(m.restarts, 0, len(m.restarts)-maxRestarts)
	}
}

// beforeRestartLocked returns the restarts of the last 30 minutes, newest first, as the report
// carries them, and forgets older ones.
func (m *Miner) beforeRestartLocked(now time.Time) []Restart {
	m.restarts = slices.DeleteFunc(m.restarts, func(r Restart) bool { return now.Sub(r.At) > restartWindow })
	out := []Restart{}
	for i := len(m.restarts) - 1; i >= 0 && len(out) < MaxReportRestarts; i-- {
		r := m.restarts[i]
		r.Lines = slices.Clone(r.Lines)
		for k := range r.Lines {
			r.Lines[k].Text = truncateRunes(r.Lines[k].Text, MaxRestartTextRunes)
		}
		out = append(out, r)
	}
	return out
}
