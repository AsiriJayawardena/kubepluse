package logtpl

import (
	"slices"
	"strings"
	"time"
	"unicode/utf8"

	"kubepulse.example.io/agent/internal/metrics"
)

// Limits of the NodeReport section (docs/specs/crds.md, "NodeReport").
const (
	// MaxReportTemplates is the most templates one report carries; the CRD enforces it too.
	MaxReportTemplates = 50
	// MaxTextRunes is the longest template text in a report.
	MaxTextRunes = 512
)

// Template is a template created recently, as the NodeReport lists it. Text is masked.
type Template struct {
	ID        string
	Namespace string
	Container string
	Level     string
	Text      string
	FirstSeen time.Time
	Count     uint64
}

// Summary is the NodeReport's logTemplates section.
type Summary struct {
	// NewTemplates5m is the number of templates created in the last 5 minutes.
	NewTemplates5m int64
	// ErrorRate5m is the share of mined lines in the last 5 minutes whose level is error.
	ErrorRate5m float64
	// Templates are the templates created in the last 5 minutes, newest first, at most
	// MaxReportTemplates.
	Templates []Template
	// BeforeRestart is what containers logged last before they restarted, newest first, at most
	// MaxReportRestarts.
	BeforeRestart []Restart
}

// Summary returns the report section, or nil until the first scan has finished.
func (m *Miner) Summary() *Summary {
	if !m.started.Load() {
		return nil
	}
	now := m.clock.Now()
	m.mu.Lock()
	defer m.mu.Unlock()
	m.pruneRecentLocked(now)

	s := &Summary{
		NewTemplates5m: int64(len(m.recent)), Templates: []Template{},
		BeforeRestart: m.beforeRestartLocked(now),
	}
	for i := len(m.recent) - 1; i >= 0 && len(s.Templates) < MaxReportTemplates; i-- {
		c := m.recent[i]
		s.Templates = append(s.Templates, Template{
			ID: c.id, Namespace: c.namespace(), Container: c.container(), Level: c.created.String(),
			Text: truncateRunes(c.text, MaxTextRunes), FirstSeen: c.firstSeen, Count: c.size,
		})
	}
	var total, errs uint64
	for _, b := range m.buckets {
		if b.start.After(now.Add(-recentWindow)) {
			total += b.total
			errs += b.errors
		}
	}
	if total > 0 {
		s.ErrorRate5m = float64(errs) / float64(total)
	}
	return s
}

// pruneRecentLocked forgets templates created more than 5 minutes ago.
func (m *Miner) pruneRecentLocked(now time.Time) {
	cut := 0
	for cut < len(m.recent) && now.Sub(m.recent[cut].firstSeen) > recentWindow {
		cut++
	}
	if cut > 0 {
		m.recent = slices.Delete(m.recent, 0, cut)
	}
}

func truncateRunes(s string, n int) string {
	if utf8.RuneCountInString(s) <= n {
		return s
	}
	return string([]rune(s)[:n])
}

// Families returns the miner's metric families: kubepulse_logtpl_events_total,
// kubepulse_logtpl_new_templates_total and kubepulse_agent_dropped_log_lines_total. Before the
// first scan it returns none.
func (m *Miner) Families() []metrics.Family {
	if !m.started.Load() {
		return nil
	}
	node := m.cfg.NodeName
	events := metrics.LogtplEventsTotal.Family()
	fresh := metrics.LogtplNewTemplatesTotal.Family()
	dropped := metrics.AgentDroppedLogLinesTotal.Family()
	dropped.Samples = append(dropped.Samples,
		metrics.AgentDroppedLogLinesTotal.Sample(float64(m.droppedRate.Load()), node, DropRateCap),
		metrics.AgentDroppedLogLinesTotal.Sample(float64(m.droppedParse.Load()), node, DropParseError),
	)

	m.mu.Lock()
	defer m.mu.Unlock()
	keys := make([]treeKey, 0, len(m.trees))
	for k := range m.trees {
		keys = append(keys, k)
	}
	slices.SortFunc(keys, func(a, b treeKey) int {
		if c := strings.Compare(a.namespace, b.namespace); c != 0 {
			return c
		}
		return strings.Compare(a.container, b.container)
	})
	for _, k := range keys {
		tr := m.trees[k]
		fresh.Samples = append(fresh.Samples, metrics.LogtplNewTemplatesTotal.Sample(float64(tr.newTotal), node, k.namespace, k.container))
		ids := make([]string, 0, len(tr.byID))
		for id := range tr.byID {
			ids = append(ids, id)
		}
		slices.Sort(ids)
		for _, id := range ids {
			c := tr.byID[id]
			for lvl := level(0); lvl < numLevels; lvl++ {
				if n := c.levels[lvl]; n > 0 {
					events.Samples = append(events.Samples,
						metrics.LogtplEventsTotal.Sample(float64(n), node, k.namespace, k.container, id, lvl.String()))
				}
			}
		}
	}
	return []metrics.Family{events, fresh, dropped}
}
