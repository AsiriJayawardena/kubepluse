package logtpl

import (
	"net/netip"
	"regexp"
	"strings"
)

// Placeholders that replace masked values. None contains a digit, so Drain treats them as
// ordinary tokens, and a later mask never matches inside one.
const (
	maskIP    = "<IP>"
	maskMAC   = "<MAC>"
	maskHost  = "<HOST>"
	maskUUID  = "<UUID>"
	maskEmail = "<EMAIL>"
	maskToken = "<TOKEN>"
	maskNum   = "<NUM>"
	maskID    = "<ID>"
)

// Mask classes of agent.logTemplates.redact.
const (
	classIPs       = "ips"
	classHostnames = "hostnames"
	classUUIDs     = "uuids"
	classNumbers   = "numbers"
	classEmails    = "emails"
	classTokens    = "tokens"
)

var (
	reUUID  = regexp.MustCompile(`(?i)\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b`)
	reEmail = regexp.MustCompile(`[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+`)
	reIPv4  = regexp.MustCompile(`\b\d{1,3}(?:\.\d{1,3}){3}\b`)
	reMAC   = regexp.MustCompile(`(?i)\b[0-9a-f]{2}(?::[0-9a-f]{2}){5}\b`)
	reIPv6  = regexp.MustCompile(`[0-9A-Fa-f]{0,4}(?::[0-9A-Fa-f]{0,4}){2,7}`)
	reHost  = regexp.MustCompile(`\b(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z][A-Za-z0-9-]{1,23}\b`)

	reJWT       = regexp.MustCompile(`\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}(?:\.[A-Za-z0-9_-]*)?`)
	reURLCreds  = regexp.MustCompile(`(://[^/\s:@]*:)[^/\s@]+@`)
	reBearer    = regexp.MustCompile(`(?i)\b(bearer)\s+\S+`)
	reBasic     = regexp.MustCompile(`(?i)\b(basic)\s+[A-Za-z0-9+/]{12,}={0,2}`)
	reAWSKey    = regexp.MustCompile(`\b(?:AKIA|ASIA|AGPA|AIDA|AROA)[A-Z0-9]{16}\b`)
	reSecretKV  = regexp.MustCompile(`(?i)(["']?[a-z0-9_.-]*(?:pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|apikey|auth(?:orization)?|credentials?|access[_-]?key|private[_-]?key|session[_-]?id|cookie|signature)(?:[_.-][a-z0-9_.-]*)?["']?\s*[=:]\s*)("(?:[^"\\]|\\.)*"|'[^']*'|\S+)`)
	reBlob      = regexp.MustCompile(`[A-Za-z0-9+/_=-]{20,}`)
	reHexLong   = regexp.MustCompile(`\b[0-9A-Fa-f]{16,}\b`)
	reHexLit    = regexp.MustCompile(`\b0[xX][0-9A-Fa-f]+\b`)
	reMixedWord = regexp.MustCompile(`\b[A-Za-z0-9]{8,}\b`)
	reNumber    = regexp.MustCompile(`\b\d+(?:[.:]\d+)*`)
)

// secretKeywords prefilter the key=value mask: a line without one cannot match it.
var secretKeywords = []string{"pass", "pwd", "secret", "token", "key", "auth", "credential", "cookie", "signature", "session"}

// hostSuffixes are the suffixes that make a name with a single dot a host name.
var hostSuffixes = map[string]bool{
	"com": true, "net": true, "org": true, "io": true, "dev": true, "local": true, "internal": true,
	"svc": true, "cluster": true, "lan": true, "corp": true, "home": true, "cloud": true, "app": true,
	"edu": true, "gov": true, "mil": true, "info": true, "biz": true, "xyz": true, "tech": true,
	"online": true, "site": true, "example": true, "test": true, "localhost": true,
}

// Masker replaces the values a log line may carry (addresses, ids, credentials) with
// placeholders. It holds only compiled patterns, so one value is safe for concurrent use.
type Masker struct {
	on   map[string]bool
	node string
}

// NewMasker returns a Masker for the given classes (agent.logTemplates.redact). nodeName, when
// the hostnames class is on, is masked as a host wherever it appears.
func NewMasker(classes []string, nodeName string) *Masker {
	m := &Masker{on: map[string]bool{}}
	for _, c := range classes {
		m.on[c] = true
	}
	if len(nodeName) >= 3 {
		m.node = nodeName
	}
	return m
}

// Mask returns s with the enabled classes replaced by placeholders. Order matters: structured
// values go first, so the generic number and word masks never see half of one.
func (m *Masker) Mask(s string) string {
	if s == "" {
		return s
	}
	lower := strings.ToLower(s)
	if m.on[classUUIDs] && strings.IndexByte(s, '-') >= 0 {
		s = reUUID.ReplaceAllLiteralString(s, maskUUID)
	}
	if m.on[classTokens] {
		s = maskSecrets(s, lower)
	}
	if m.on[classEmails] && strings.IndexByte(s, '@') >= 0 {
		s = reEmail.ReplaceAllLiteralString(s, maskEmail)
	}
	if m.on[classIPs] {
		s = maskIPs(s)
	}
	if m.on[classHostnames] {
		s = m.maskHosts(s)
	}
	if m.on[classTokens] && len(s) >= 16 {
		s = maskBlobs(s)
	}
	if m.on[classNumbers] {
		s = maskNumbers(s)
	}
	return s
}

// maskSecrets masks credentials that have a recognisable shape or key. lower is the lower-cased
// original line, used only to skip patterns that cannot match.
func maskSecrets(s, lower string) string {
	if strings.Contains(s, "eyJ") {
		s = reJWT.ReplaceAllLiteralString(s, maskToken)
	}
	if strings.Contains(s, "://") {
		s = reURLCreds.ReplaceAllString(s, "${1}"+maskToken+"@")
	}
	if strings.Contains(lower, "bearer") {
		s = reBearer.ReplaceAllString(s, "${1} "+maskToken)
	}
	if strings.Contains(lower, "basic") {
		s = reBasic.ReplaceAllStringFunc(s, func(match string) string {
			// "basic authentication" is prose; a credential mixes letters and digits or ends in "=".
			f := strings.Fields(match)
			if len(f) == 2 && (looksSecret(f[1], 12) || strings.HasSuffix(f[1], "=")) {
				return f[0] + " " + maskToken
			}
			return match
		})
	}
	if strings.Contains(s, "AKIA") || strings.Contains(s, "ASIA") || strings.Contains(s, "AGPA") ||
		strings.Contains(s, "AIDA") || strings.Contains(s, "AROA") {
		s = reAWSKey.ReplaceAllLiteralString(s, maskToken)
	}
	if containsAny(lower, secretKeywords) && (strings.IndexByte(s, '=') >= 0 || strings.IndexByte(s, ':') >= 0) {
		s = reSecretKV.ReplaceAllStringFunc(s, func(match string) string {
			sm := reSecretKV.FindStringSubmatch(match)
			if sm == nil || strings.HasPrefix(sm[2], maskToken) { // already masked
				return match
			}
			return sm[1] + maskToken
		})
	}
	return s
}

func containsAny(s string, subs []string) bool {
	for _, sub := range subs {
		if strings.Contains(s, sub) {
			return true
		}
	}
	return false
}

// maskIPs masks IPv4, IPv6 and MAC addresses, with any port or prefix length left to the number mask.
func maskIPs(s string) string {
	if strings.IndexByte(s, '.') >= 0 {
		s = reIPv4.ReplaceAllLiteralString(s, maskIP)
	}
	if strings.Count(s, ":") >= 2 {
		s = reMAC.ReplaceAllLiteralString(s, maskMAC)
		s = maskIPv6(s)
	}
	return s
}

// maskIPv6 replaces candidate groups that parse as IPv6 addresses and stand alone (not inside a
// longer word, so a C++ "std::vector" or a timestamp is left alone).
func maskIPv6(s string) string {
	idx := reIPv6.FindAllStringIndex(s, -1)
	if len(idx) == 0 {
		return s
	}
	var b strings.Builder
	last := 0
	for _, loc := range idx {
		start, end := loc[0], loc[1]
		cand := s[start:end]
		trimmed := false
		if !validIPv6(cand) {
			// A trailing colon is punctuation: "2001:db8::1: refused".
			if strings.HasSuffix(cand, ":") && validIPv6(cand[:len(cand)-1]) {
				end--
				trimmed = true
			} else {
				continue
			}
		}
		if start > 0 && isWordOrColon(s[start-1]) {
			continue
		}
		if end < len(s) && !trimmed && isWordOrColon(s[end]) {
			continue
		}
		b.WriteString(s[last:start])
		b.WriteString(maskIP)
		last = end
	}
	b.WriteString(s[last:])
	return b.String()
}

func validIPv6(cand string) bool {
	a, err := netip.ParseAddr(cand)
	return err == nil && a.Is6()
}

func isWordOrColon(c byte) bool {
	return c == ':' || c == '_' || (c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z')
}

// maskHosts masks this node's name and fully qualified names.
func (m *Masker) maskHosts(s string) string {
	if m.node != "" && strings.Contains(s, m.node) {
		s = strings.ReplaceAll(s, m.node, maskHost)
	}
	if strings.IndexByte(s, '.') < 0 {
		return s
	}
	return reHost.ReplaceAllStringFunc(s, func(match string) string {
		dots := strings.Count(match, ".")
		if dots >= 2 {
			return maskHost
		}
		suffix := strings.ToLower(match[strings.LastIndexByte(match, '.')+1:])
		if hostSuffixes[suffix] {
			return maskHost
		}
		return match
	})
}

// maskBlobs masks long hex strings and long high-entropy strings (base64, API keys).
func maskBlobs(s string) string {
	s = reHexLong.ReplaceAllStringFunc(s, func(match string) string {
		if isAllDigits(match) {
			return maskNum
		}
		return maskToken
	})
	return reBlob.ReplaceAllStringFunc(s, maskBlob)
}

func isAllDigits(s string) bool {
	for i := 0; i < len(s); i++ {
		if s[i] < '0' || s[i] > '9' {
			return false
		}
	}
	return s != ""
}

// maskBlob decides whether one run of base64-like characters is a secret. A run that starts
// with "/" is a path: its segments are judged one by one, so "/var/lib/kubelet" survives.
func maskBlob(c string) string {
	if !strings.HasPrefix(c, "/") && looksSecret(c, 24) {
		return maskToken
	}
	if !strings.Contains(c, "/") {
		return c
	}
	parts := strings.Split(c, "/")
	for i, p := range parts {
		if looksSecret(p, 16) {
			parts[i] = maskToken
		}
	}
	return strings.Join(parts, "/")
}

// looksSecret reports whether a string of at least minLen characters mixes letters and digits,
// or (when long) upper and lower case, as a key or token does and a word or path does not.
func looksSecret(s string, minLen int) bool {
	if len(s) < minLen {
		return false
	}
	var digit, upper, lower bool
	for i := 0; i < len(s); i++ {
		switch c := s[i]; {
		case c >= '0' && c <= '9':
			digit = true
		case c >= 'A' && c <= 'Z':
			upper = true
		case c >= 'a' && c <= 'z':
			lower = true
		}
	}
	if digit && (upper || lower) {
		return true
	}
	return len(s) >= 40 && upper && lower
}

// maskNumbers masks hex literals, words that mix letters and digits (ids, hashes) and numbers.
func maskNumbers(s string) string {
	if !hasDigit(s) {
		return s
	}
	s = reHexLit.ReplaceAllLiteralString(s, maskNum)
	s = reMixedWord.ReplaceAllStringFunc(s, func(w string) string {
		if hasDigit(w) && hasLetter(w) {
			return maskID
		}
		return w
	})
	return reNumber.ReplaceAllLiteralString(s, maskNum)
}

func hasLetter(s string) bool {
	for i := 0; i < len(s); i++ {
		if c := s[i] | 0x20; c >= 'a' && c <= 'z' {
			return true
		}
	}
	return false
}
