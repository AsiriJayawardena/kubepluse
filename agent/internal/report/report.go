// Package report writes the NodeReport status (docs/specs/crds.md, "NodeReport") with
// server-side apply and field manager "kubepulse-agent".
//
// A report is written when it differs significantly from the last one written, and otherwise
// when the last write is agent.reportSeconds old (the max-age refresh), so a quiet node costs one
// write per reportSeconds. Significant changes are: the agent version, the upgrade window (active
// or reasons), a probe ratio appearing, disappearing or moving more than 0.2, and a condition's
// status or reason. A significant change is written at once, but never sooner than one heartbeat
// interval after the previous write. The API-server latency, log-template and data-channel
// counters ride along with the next write. In large-cluster mode the rule stays the same; the
// heartbeat interval and the max age grow with the node count (Config.Intervals).
//
// The probes and upgrade-window sub-systems feed probes and upgradeWindow, and trigger an
// evaluation when they change. The log-template section is capped at 50 templates here as well
// as in the miner. The data channel arrives in a later Phase 2 slice; until then that field is
// omitted, which readers treat as unknown.
package report

import (
	"context"
	"log/slog"
	"math"
	"slices"
	"time"

	"k8s.io/utils/clock"

	"kubepulse.example.io/agent/internal/kube"
)

// ProbeRatioThreshold is the probe-ratio move that triggers an immediate report.
const ProbeRatioThreshold = 0.2

// Condition types and reasons the reporter sets itself.
const (
	ConditionReporting = "Reporting"
	ReasonOK           = "Ok"
)

// Status is the NodeReport status. Optional sections are omitted when no sub-system feeds them.
type Status struct {
	AgentVersion  string         `json:"agentVersion"`
	ReportedAt    string         `json:"reportedAt"`
	UpgradeWindow *UpgradeWindow `json:"upgradeWindow,omitempty"`
	Probes        *Probes        `json:"probes,omitempty"`
	LogTemplates  *LogTemplates  `json:"logTemplates,omitempty"`
	DataChannel   *DataChannel   `json:"dataChannel,omitempty"`
	Conditions    []Condition    `json:"conditions"`
}

// UpgradeWindow is the upgrade-window state (agent-protocol.md, "Upgrade window marking").
type UpgradeWindow struct {
	Active  bool     `json:"active"`
	Since   string   `json:"since,omitempty"`
	Reasons []string `json:"reasons"`
}

// Probes are the probe success ratios (0-1) and the API-server latency.
type Probes struct {
	CrossNodeSuccess    *float64 `json:"crossNodeSuccess,omitempty"`
	DNSSuccess          *float64 `json:"dnsSuccess,omitempty"`
	LargePayloadSuccess *float64 `json:"largePayloadSuccess,omitempty"`
	APIServerLatencyMs  *int64   `json:"apiServerLatencyMs,omitempty"`
}

// MaxLogTemplates is the most templates a report lists. The CRD enforces it with maxItems, so a
// longer list would make the API server reject the whole status.
const MaxLogTemplates = 50

// MaxLogTemplateText is the longest template text, in characters (the CRD's maxLength).
const MaxLogTemplateText = 512

// MaxLogRestarts, MaxLogRestartLines and MaxLogRestartText bound the list of restarts (the CRD's maxItems
// and maxLength).
const (
	MaxLogRestarts     = 20
	MaxLogRestartLines = 3
	MaxLogRestartText  = 256
)

// LogTemplates summarizes log-template mining over the last 5 minutes.
type LogTemplates struct {
	NewTemplates5m int64         `json:"newTemplates5m"`
	ErrorRate5m    float64       `json:"errorRate5m"`
	Templates      []LogTemplate `json:"templates"`
	// BeforeRestart is what containers logged last before a restart of the last 30 minutes, newest first.
	BeforeRestart []LogRestart `json:"beforeRestart,omitempty"`
}

// LogRestart is the last masked patterns of one container before it restarted, in the order of the log.
type LogRestart struct {
	Namespace string    `json:"namespace"`
	Pod       string    `json:"pod"`
	Container string    `json:"container"`
	At        string    `json:"at"`
	Lines     []LogLine `json:"lines"`
}

// LogLine is one masked pattern.
type LogLine struct {
	Level string `json:"level"`
	Text  string `json:"text"`
}

// LogTemplate is one masked template created in the last 5 minutes.
type LogTemplate struct {
	ID        string `json:"id"`
	Namespace string `json:"namespace"`
	Container string `json:"container"`
	Level     string `json:"level"`
	Text      string `json:"text"`
	FirstSeen string `json:"firstSeen"`
	Count     int64  `json:"count"`
}

// DataChannel summarizes the remote-write path.
type DataChannel struct {
	LastSuccess  string `json:"lastSuccess,omitempty"`
	QueueBytes   int64  `json:"queueBytes"`
	DroppedTotal int64  `json:"droppedTotal"`
}

// Condition is a Kubernetes-style condition.
type Condition struct {
	Type               string `json:"type"`
	Status             string `json:"status"`
	Reason             string `json:"reason"`
	Message            string `json:"message"`
	LastTransitionTime string `json:"lastTransitionTime"`
}

// ConditionInput is a condition without its transition time, which the reporter maintains.
type ConditionInput struct {
	Type, Status, Reason, Message string
}

// Inputs feed the report. Every field is optional.
type Inputs struct {
	// APIServerLatency is the last heartbeat round trip.
	APIServerLatency func() (time.Duration, bool)
	// Probes returns the probe ratios, or nil.
	Probes func() *Probes
	// Window returns the upgrade window, or nil.
	Window func() *UpgradeWindow
	// LogTemplates returns the log-template summary, or nil.
	LogTemplates func() *LogTemplates
	// DataChannel returns the data-channel summary, or nil.
	DataChannel func() *DataChannel
	// Conditions returns conditions besides Reporting (for example FactsPublished).
	Conditions func() []ConditionInput
}

// Writer writes the NodeReport status (kube.StatusWriter).
type Writer interface {
	Write(ctx context.Context, status map[string]any) error
}

// Config configures a Reporter.
type Config struct {
	Writer       Writer
	AgentVersion string
	// MaxAge is agent.reportSeconds: an unchanged report is rewritten this often.
	MaxAge time.Duration
	// CheckInterval is how often inputs are compared with the last report, and the minimum gap
	// between two writes. The agent uses the heartbeat interval.
	CheckInterval time.Duration
	// Intervals, when set, returns the effective check interval and max age, which large-cluster
	// mode scales with the node count (package largecluster). A value that is not positive
	// falls back to CheckInterval or MaxAge.
	Intervals func() (check, maxAge time.Duration)
	Inputs    Inputs
	// Clock defaults to the real clock.
	Clock clock.WithTicker
	// Logger defaults to slog.Default().
	Logger *slog.Logger
}

// Reporter writes the NodeReport.
type Reporter struct {
	cfg     Config
	trigger chan struct{}

	// Only Run's goroutine touches these.
	last      *Status
	lastWrite time.Time
	failing   bool
}

// New returns a Reporter. It panics when Writer is nil or an interval is not positive.
func New(cfg Config) *Reporter {
	if cfg.Writer == nil || cfg.MaxAge <= 0 || cfg.CheckInterval <= 0 {
		panic("report: Writer, MaxAge and CheckInterval are required")
	}
	if cfg.Clock == nil {
		cfg.Clock = clock.RealClock{}
	}
	if cfg.Logger == nil {
		cfg.Logger = slog.Default()
	}
	return &Reporter{cfg: cfg, trigger: make(chan struct{}, 1)}
}

// Trigger asks for an evaluation now instead of at the next check. It never blocks.
func (r *Reporter) Trigger() {
	select {
	case r.trigger <- struct{}{}:
	default:
	}
}

// Run writes reports until ctx is done.
func (r *Reporter) Run(ctx context.Context) {
	for {
		if _, err := r.step(ctx); err != nil && ctx.Err() == nil {
			if !r.failing {
				r.cfg.Logger.Warn("NodeReport not written; retrying at the next check", "err", err)
			}
			r.failing = true
		}
		check, _ := r.intervals()
		t := r.cfg.Clock.NewTimer(check)
		select {
		case <-ctx.Done():
			t.Stop()
			return
		case <-r.trigger:
			t.Stop()
		case <-t.C():
		}
	}
}

// step builds the report and writes it when due. It reports whether it wrote.
func (r *Reporter) step(ctx context.Context) (bool, error) {
	now := r.cfg.Clock.Now()
	cur := r.build(now)
	if r.last != nil {
		check, maxAge := r.intervals()
		age := now.Sub(r.lastWrite)
		_, changed := significant(r.last, cur)
		if age < maxAge && (!changed || age < check) {
			return false, nil
		}
	}
	m, err := kube.ToJSONMap(cur)
	if err != nil {
		return false, err
	}
	if err := r.cfg.Writer.Write(ctx, m); err != nil {
		return false, err
	}
	if r.failing {
		r.cfg.Logger.Info("NodeReport written again")
	}
	if why, changed := significant(r.last, cur); changed {
		r.cfg.Logger.Debug("NodeReport written", "reason", why)
	}
	r.failing = false
	r.last = cur
	r.lastWrite = now
	return true, nil
}

// intervals returns the effective check interval and max age.
func (r *Reporter) intervals() (check, maxAge time.Duration) {
	check, maxAge = r.cfg.CheckInterval, r.cfg.MaxAge
	if r.cfg.Intervals != nil {
		c, m := r.cfg.Intervals()
		if c > 0 {
			check = c
		}
		if m > 0 {
			maxAge = m
		}
	}
	return check, maxAge
}

// build assembles the report from the inputs. Transition times carry over from the last report
// written while a condition's status is unchanged.
func (r *Reporter) build(now time.Time) *Status {
	in := r.cfg.Inputs
	ts := now.UTC().Format(time.RFC3339)
	s := &Status{AgentVersion: r.cfg.AgentVersion, ReportedAt: ts}
	if in.Window != nil {
		s.UpgradeWindow = in.Window()
	}
	if in.Probes != nil {
		s.Probes = in.Probes()
	}
	if in.APIServerLatency != nil {
		if d, ok := in.APIServerLatency(); ok {
			if s.Probes == nil {
				s.Probes = &Probes{}
			} else {
				p := *s.Probes
				s.Probes = &p
			}
			ms := d.Milliseconds()
			s.Probes.APIServerLatencyMs = &ms
		}
	}
	if in.LogTemplates != nil {
		s.LogTemplates = capLogTemplates(in.LogTemplates())
	}
	if in.DataChannel != nil {
		s.DataChannel = in.DataChannel()
	}

	inputs := []ConditionInput{{Type: ConditionReporting, Status: "True", Reason: ReasonOK}}
	if in.Conditions != nil {
		inputs = append(inputs, in.Conditions()...)
	}
	for _, c := range inputs {
		ltt := ts
		if prev := r.condition(c.Type); prev != nil && prev.Status == c.Status {
			ltt = prev.LastTransitionTime
		}
		s.Conditions = append(s.Conditions, Condition{
			Type: c.Type, Status: c.Status, Reason: c.Reason, Message: c.Message, LastTransitionTime: ltt,
		})
	}
	return s
}

// capLogTemplates enforces the section's size bounds on a copy, whatever the source returned.
func capLogTemplates(in *LogTemplates) *LogTemplates {
	if in == nil {
		return nil
	}
	out := *in
	n := min(len(in.Templates), MaxLogTemplates)
	out.Templates = make([]LogTemplate, n)
	copy(out.Templates, in.Templates[:n])
	for i := range out.Templates {
		out.Templates[i].Text = cutRunes(out.Templates[i].Text, MaxLogTemplateText)
	}
	out.BeforeRestart = slices.Clone(in.BeforeRestart[:min(len(in.BeforeRestart), MaxLogRestarts)])
	for i := range out.BeforeRestart {
		lines := out.BeforeRestart[i].Lines
		lines = slices.Clone(lines[:min(len(lines), MaxLogRestartLines)])
		for k := range lines {
			lines[k].Text = cutRunes(lines[k].Text, MaxLogRestartText)
		}
		out.BeforeRestart[i].Lines = lines
	}
	return &out
}

func cutRunes(s string, n int) string {
	if r := []rune(s); len(r) > n {
		return string(r[:n])
	}
	return s
}

func (r *Reporter) condition(typ string) *Condition {
	if r.last == nil {
		return nil
	}
	for i := range r.last.Conditions {
		if r.last.Conditions[i].Type == typ {
			return &r.last.Conditions[i]
		}
	}
	return nil
}

// significant reports whether cur differs from prev enough to write at once, and why.
func significant(prev, cur *Status) (string, bool) {
	if prev == nil {
		return "first report", true
	}
	if prev.AgentVersion != cur.AgentVersion {
		return "agent version", true
	}
	if windowChanged(prev.UpgradeWindow, cur.UpgradeWindow) {
		return "upgrade window", true
	}
	var pp, cp Probes
	if prev.Probes != nil {
		pp = *prev.Probes
	}
	if cur.Probes != nil {
		cp = *cur.Probes
	}
	for _, pair := range []struct {
		name string
		a, b *float64
	}{
		{"crossNodeSuccess", pp.CrossNodeSuccess, cp.CrossNodeSuccess},
		{"dnsSuccess", pp.DNSSuccess, cp.DNSSuccess},
		{"largePayloadSuccess", pp.LargePayloadSuccess, cp.LargePayloadSuccess},
	} {
		if ratioMoved(pair.a, pair.b) {
			return "probe " + pair.name, true
		}
	}
	if len(prev.Conditions) != len(cur.Conditions) {
		return "conditions", true
	}
	for i := range cur.Conditions {
		p, c := prev.Conditions[i], cur.Conditions[i]
		if p.Type != c.Type || p.Status != c.Status || p.Reason != c.Reason {
			return "condition " + c.Type, true
		}
	}
	return "", false
}

func windowChanged(a, b *UpgradeWindow) bool {
	if (a == nil) != (b == nil) {
		return true
	}
	if a == nil {
		return false
	}
	if a.Active != b.Active {
		return true
	}
	ra, rb := slices.Clone(a.Reasons), slices.Clone(b.Reasons)
	slices.Sort(ra)
	slices.Sort(rb)
	return !slices.Equal(ra, rb)
}

func ratioMoved(a, b *float64) bool {
	if (a == nil) != (b == nil) {
		return true
	}
	return a != nil && math.Abs(*a-*b) > ProbeRatioThreshold
}
