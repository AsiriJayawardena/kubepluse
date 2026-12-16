package config

import (
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"
)

// Log-template defaults (docs/specs/config.md: agent.logTemplates).
const (
	DefaultLogTemplatePaths      = "/var/log/pods"
	DefaultLogTemplateRedact     = "ips,hostnames,uuids,numbers,emails,tokens"
	DefaultMaxTemplates          = 500
	DefaultSimilarityThreshold   = 0.5
	DefaultDrainDepth            = 4
	DefaultMaxLinesPerSecond     = 1000
	DefaultMaxOpenLogFiles       = 256
	MinDrainDepth                = 3
	MaxDrainDepth                = 16
	MaxLogTemplatePaths          = 8
	MaxLinesPerSecondLimit       = 1_000_000
	MaxOpenLogFilesLimit         = 4096
	logTemplateRootPrefix        = "/var/log/"
	defaultLogTemplatePersistGap = 5 * time.Minute
)

// RedactClasses are the values agent.logTemplates.redact accepts.
var RedactClasses = []string{"ips", "hostnames", "uuids", "numbers", "emails", "tokens"}

// LogTemplates is the log-template mining configuration (agent.logTemplates).
type LogTemplates struct {
	// Enabled starts log mining.
	Enabled bool
	// Paths are host paths under /var/log; the agent reads each under HostRoot.
	Paths []string
	// MaxTemplatesPerContainer caps the templates of one (namespace, container) tree.
	MaxTemplatesPerContainer int
	// SimilarityThreshold is Drain's sim_th.
	SimilarityThreshold float64
	// Depth is Drain's parse-tree depth.
	Depth int
	// Redact lists the mask classes that run before mining.
	Redact []string
	// MaxLinesPerSecond is the per-node cap on mined lines.
	MaxLinesPerSecond int
	// MaxOpenFiles caps the log files tailed at once.
	MaxOpenFiles int
}

// PersistInterval is how often the Drain trees are saved.
func (LogTemplates) PersistInterval() time.Duration { return defaultLogTemplatePersistGap }

// logTemplateRaw holds the settings the loader reads as strings.
type logTemplateRaw struct{ paths, redact, threshold string }

func (l *loader) logTemplateVars(t *LogTemplates, raw *logTemplateRaw) {
	l.boolVar(&t.Enabled, "logtpl-enabled", "KUBEPULSE_LOGTPL_ENABLED", false,
		"mine log templates from the container logs on this node")
	l.stringVar(&raw.paths, "logtpl-paths", "KUBEPULSE_LOGTPL_PATHS", DefaultLogTemplatePaths,
		"comma-separated host paths under /var/log that hold the CRI pod logs")
	l.intVar(&t.MaxTemplatesPerContainer, "logtpl-max-templates-per-container", "KUBEPULSE_LOGTPL_MAX_TEMPLATES_PER_CONTAINER",
		DefaultMaxTemplates, "templates kept per (namespace, container)")
	l.stringVar(&raw.threshold, "logtpl-similarity-threshold", "KUBEPULSE_LOGTPL_SIMILARITY_THRESHOLD",
		strconv.FormatFloat(DefaultSimilarityThreshold, 'f', -1, 64), "Drain similarity threshold, above 0 and at most 1")
	l.intVar(&t.Depth, "logtpl-depth", "KUBEPULSE_LOGTPL_DEPTH", DefaultDrainDepth, "Drain parse-tree depth")
	l.stringVar(&raw.redact, "logtpl-redact", "KUBEPULSE_LOGTPL_REDACT", DefaultLogTemplateRedact,
		"comma-separated mask classes: "+strings.Join(RedactClasses, ", ")+" (empty means all)")
	l.intVar(&t.MaxLinesPerSecond, "logtpl-max-lines-per-second", "KUBEPULSE_LOGTPL_MAX_LINES_PER_SECOND",
		DefaultMaxLinesPerSecond, "per-node cap on mined log lines per second")
	l.intVar(&t.MaxOpenFiles, "logtpl-max-open-files", "KUBEPULSE_LOGTPL_MAX_OPEN_FILES",
		DefaultMaxOpenLogFiles, "container log files tailed at once")
}

// finish parses the list and float settings.
func (t *LogTemplates) finish(raw logTemplateRaw) error {
	t.Paths = splitList(raw.paths)
	t.Redact = splitList(raw.redact)
	f, err := strconv.ParseFloat(strings.TrimSpace(raw.threshold), 64)
	if err != nil {
		return fmt.Errorf("log template similarity threshold %q is not a number", raw.threshold)
	}
	t.SimilarityThreshold = f
	return nil
}

// validate checks the settings only while mining is on, so a disabled feature never stops the
// agent from starting.
func (t LogTemplates) validate() error {
	if !t.Enabled {
		return nil
	}
	var errs []error
	if len(t.Paths) < 1 || len(t.Paths) > MaxLogTemplatePaths {
		errs = append(errs, fmt.Errorf("log template paths: want 1-%d, got %d", MaxLogTemplatePaths, len(t.Paths)))
	}
	for _, p := range t.Paths {
		if !isCleanAbs(p) || !strings.HasPrefix(p, logTemplateRootPrefix) {
			errs = append(errs, fmt.Errorf("log template path %q must be a clean absolute path under %s", p, logTemplateRootPrefix))
		}
	}
	if t.MaxTemplatesPerContainer < 1 {
		errs = append(errs, fmt.Errorf("log template limit per container %d must be at least 1", t.MaxTemplatesPerContainer))
	}
	if t.SimilarityThreshold <= 0 || t.SimilarityThreshold > 1 {
		errs = append(errs, fmt.Errorf("log template similarity threshold %v must be above 0 and at most 1", t.SimilarityThreshold))
	}
	if t.Depth < MinDrainDepth || t.Depth > MaxDrainDepth {
		errs = append(errs, fmt.Errorf("log template depth %d is outside %d-%d", t.Depth, MinDrainDepth, MaxDrainDepth))
	}
	for _, c := range t.Redact {
		if !slices.Contains(RedactClasses, c) {
			errs = append(errs, fmt.Errorf("log template redact class %q: want one of %s", c, strings.Join(RedactClasses, ", ")))
		}
	}
	if t.MaxLinesPerSecond < 1 || t.MaxLinesPerSecond > MaxLinesPerSecondLimit {
		errs = append(errs, fmt.Errorf("log template line cap %d/s is outside 1-%d", t.MaxLinesPerSecond, MaxLinesPerSecondLimit))
	}
	if t.MaxOpenFiles < 1 || t.MaxOpenFiles > MaxOpenLogFilesLimit {
		errs = append(errs, fmt.Errorf("log template open-file cap %d is outside 1-%d", t.MaxOpenFiles, MaxOpenLogFilesLimit))
	}
	return errors.Join(errs...)
}
