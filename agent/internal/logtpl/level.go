package logtpl

import (
	"regexp"
	"strconv"
	"strings"
)

// headBytes is how much of a line the plain-token level search looks at: a level token comes
// first in nearly every format, and a word later in the message ("no error found") is not one.
const headBytes = 128

var (
	reJSONLevel   = regexp.MustCompile(`"(?:level|severity|lvl)"\s*:\s*(?:"([^"]*)"|(\d+))`)
	reLogfmtLevel = regexp.MustCompile(`(?i)\b(?:level|lvl|severity)=["']?([a-z]+)`)
	reKlog        = regexp.MustCompile(`^[IWEF]\d{4} `)
	reLevelToken  = regexp.MustCompile(`\b(?:ERROR|ERR|FATAL|PANIC|CRITICAL|CRIT|WARN|WARNING|INFO|DEBUG|TRACE|NOTICE)\b|\[(?i:error|err|fatal|panic|critical|warn|warning|info|debug|trace|notice)\]`)
)

// detectLevel returns the level of a log message (agent-protocol.md, "Log templates (Drain)"):
// a JSON level field, else a logfmt level, a klog prefix or a level token, else unknown. It
// runs on the message before masking, because masking numbers would break a JSON document.
func detectLevel(msg string) level {
	if strings.HasPrefix(msg, "{") {
		if m := reJSONLevel.FindStringSubmatch(msg); m != nil {
			if m[2] != "" {
				if n, err := strconv.Atoi(m[2]); err == nil {
					return numericLevel(n)
				}
			} else if l, ok := levelFromName(m[1]); ok {
				return l
			}
		}
	}
	if strings.Contains(msg, "=") {
		if m := reLogfmtLevel.FindStringSubmatch(msg); m != nil {
			if l, ok := levelFromName(m[1]); ok {
				return l
			}
		}
	}
	if reKlog.MatchString(msg) {
		switch msg[0] {
		case 'E', 'F':
			return levelError
		case 'W':
			return levelWarn
		default:
			return levelInfo
		}
	}
	head := msg
	if len(head) > headBytes {
		head = head[:headBytes]
	}
	if tok := reLevelToken.FindString(head); tok != "" {
		if l, ok := levelFromName(strings.Trim(tok, "[]")); ok {
			return l
		}
	}
	return levelUnknown
}

// numericLevel maps the numeric levels of pino and bunyan (30 info, 40 warn, 50 error, 60 fatal).
func numericLevel(n int) level {
	switch {
	case n >= 50:
		return levelError
	case n >= 40:
		return levelWarn
	default:
		return levelInfo
	}
}

// levelFromName maps a level name onto the four metric values: fatal, panic and critical are
// errors; debug, trace and notice are info.
func levelFromName(name string) (level, bool) {
	switch strings.ToLower(name) {
	case "error", "err", "fatal", "panic", "dpanic", "critical", "crit", "severe", "alert", "emerg", "emergency":
		return levelError, true
	case "warn", "warning":
		return levelWarn, true
	case "info", "information", "notice", "debug", "trace", "verbose":
		return levelInfo, true
	default:
		return levelUnknown, false
	}
}
