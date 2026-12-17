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

	reJWT      = regexp.MustCompile(`\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]{5,}(?:\.[A-Za-z0-9_-]*)?`)
	reURLCreds = regexp.MustCompile(`(://[^/\s:@]*:)[^/\s@]+@`)
	reBearer   = regexp.MustCompile(`(?i)\b(bearer)\s+\S+`)
	reBasic    = regexp.MustCompile(`(?i)\b(basic)\s+[A-Za-z0-9+/]{12,}={0,2}`)
	reAWSKey   = regexp.MustCompile(`\b(?:AKIA|ASIA|AGPA|AIDA|AROA)[A-Z0-9]{16}\b`)
	reSecretKV = regexp.MustCompile(`(?i)(["']?[a-z0-9_.-]*(?:pass(?:word|wd|phrase)?|pwd|secret|token|api[_-]?key|apikey|auth(?:orization)?|credentials?|access[_-]?key|private[_-]?key|session[_-]?id|cookie|signature)(?:[_.-][a-z0-9_.-]*)?["']?\s*[=:]\s*)("(?:[^"\\]|\\.)*"|'[^']*'|\S+)`)
	reBlob     = regexp.MustCompile(`[A-Za-z0-9+/_=-]{20,}`)
	reHexLong  = regexp.MustCompile(`\b[0-9A-Fa-f]{16,}\b`)

	// "Authorization: Basic <b64>": the credential is masked whatever its shape (no digit or "="
	// is needed), because the key says it is one.
	reAuthScheme = regexp.MustCompile(`(?i)\b((?:proxy-)?authorization["']?\s*[=:]\s*["']?(?:basic|bearer|digest|negotiate)\s+)\S+`)
	// "--password hunter2", "--db-api-key abc": a flag whose name has a sensitive segment, with its
	// value in the next word. The "=value" form is covered by reSecretKV. A "--password-file" flag
	// is masked too, as in core (its path is not a secret, but a template loses nothing by it).
	reFlagValue = regexp.MustCompile(`(?i)(^|[\s"'(\[])(--(?:[a-z0-9]+[-_])*` +
		`(?:password|passwd|passphrase|pwd|pass|secrets?|tokens?|api[_-]?keys?|apikeys?|apikeyfile|access[_-]?keys?|secret[_-]?keys?|client[_-]?secrets?|credentials?|private[_-]?keys?|keys?|keyfile)` +
		`(?:[-_][a-z0-9]+)*)(\s+|=)("[^"]*"|'[^']*'|\S+)`)
	// "password is X", "token X": a secret word followed by its value in prose.
	reProse = regexp.MustCompile(`(?i)\b(password|passwd|passphrase|pwd|secret|token|api[_ -]?key|apikey|access[_ -]?key|credentials?)(["']?)(\s+(?:(?:is|was|are|set\s+to|equals)\s+)?)("[^"]*"|'[^']*'|\S+)`)
	// "curl -u user:pass", "--user user:pass".
	reUserPass = regexp.MustCompile(`(?i)((?:^|\s)(?:-u|--user|--proxy-user)(?:\s+|=)["']?[^\s:"']+:)([^\s"']+)`)
	// "user:pass@host" without a scheme (with a scheme reURLCreds has already run).
	reBareUserinfo = regexp.MustCompile(`(^|[\s"'(=,])([^\s:@/"'<>]+:)([^\s@/"'<>]+)@([A-Za-z0-9])`)
)

// secretKeywords prefilter the key=value mask: a line without one cannot match it.
var secretKeywords = []string{"pass", "pwd", "secret", "token", "key", "auth", "credential", "cookie", "signature", "session"}

// proseStop are the words that follow "password is" and the like without being a value:
// "token is expired", "password is required". Without a verb the value must look like one.
var proseStop = map[string]bool{
	"required": true, "invalid": true, "incorrect": true, "wrong": true, "empty": true, "missing": true,
	"expired": true, "not": true, "too": true, "valid": true, "null": true, "nil": true, "none": true,
	"unset": true, "set": true, "blank": true, "disabled": true, "enabled": true, "mandatory": true,
	"rejected": true, "revoked": true, "unknown": true, "a": true, "an": true, "the": true, "no": true,
	"being": true, "already": true, "used": true, "stored": true, "ignored": true, "deprecated": true,
	"ok": true, "and": true, "for": true, "of": true, "or": true, "in": true, "to": true, "must": true,
	"should": true, "can": true, "cannot": true, "has": true, "have": true, "does": true, "did": true,
	"expires": true, "refreshed": true, "rotated": true, "provided": true, "supplied": true, "present": true,
}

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

// Mask returns s with the enabled classes replaced by placeholders. Credentials with a
// recognisable key or shape (key=value secrets, Bearer, JWT, URL userinfo) are masked on the
// whole line first, because they can span words. Then every word that could hold a value (one
// with a digit, '@', ':', '.' or 20 or more characters) goes through the per-value masks in
// order, so the generic number and word masks never see half of a structured value. Plain words
// are copied, which keeps the cost of a typical line low.
func (m *Masker) Mask(s string) string {
	if s == "" {
		return s
	}
	if m.on[classTokens] {
		s = maskSecrets(s, strings.ToLower(s))
	}
	if m.node != "" && m.on[classHostnames] && strings.Contains(s, m.node) {
		s = strings.ReplaceAll(s, m.node, maskHost)
	}
	var b strings.Builder
	b.Grow(len(s))
	for i := 0; i < len(s); {
		j := i
		for j < len(s) && !isSpace(s[j]) {
			j++
		}
		if j > i {
			w := s[i:j]
			if needsMasking(w) {
				w = m.maskWord(w)
			}
			b.WriteString(w)
		}
		k := j
		for k < len(s) && isSpace(s[k]) {
			k++
		}
		b.WriteString(s[j:k])
		i = k
	}
	return b.String()
}

func isSpace(c byte) bool { return c == ' ' || c == '\t' || c == '\n' || c == '\r' }

// needsMasking is the cheap test that lets plain words skip the regular expressions.
func needsMasking(w string) bool {
	if len(w) >= 20 {
		return true
	}
	for i := 0; i < len(w); i++ {
		switch c := w[i]; {
		case c >= '0' && c <= '9', c == '@', c == ':', c == '.':
			return true
		}
	}
	return false
}

// maskWord applies the per-value masks to one word.
func (m *Masker) maskWord(w string) string {
	if m.on[classUUIDs] && len(w) >= 36 && strings.IndexByte(w, '-') >= 0 {
		w = reUUID.ReplaceAllLiteralString(w, maskUUID)
	}
	if m.on[classEmails] && strings.IndexByte(w, '@') >= 0 {
		w = reEmail.ReplaceAllLiteralString(w, maskEmail)
	}
	if m.on[classIPs] {
		w = maskIPs(w)
	}
	if m.on[classHostnames] {
		w = maskHosts(w)
	}
	if m.on[classTokens] && len(w) >= 16 {
		w = maskBlobs(w)
	}
	if m.on[classNumbers] {
		w = maskNumbers(w)
	}
	return w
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
	if strings.IndexByte(s, '@') >= 0 && strings.IndexByte(s, ':') >= 0 {
		s = reBareUserinfo.ReplaceAllString(s, "${1}${2}"+maskToken+"@${4}")
	}
	if strings.Contains(lower, "authorization") {
		s = reAuthScheme.ReplaceAllString(s, "${1}"+maskToken)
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
	if strings.Contains(lower, "-u") || strings.Contains(lower, "--user") || strings.Contains(lower, "--proxy-user") {
		s = reUserPass.ReplaceAllStringFunc(s, func(match string) string {
			sm := reUserPass.FindStringSubmatch(match)
			// "docker run -u 1000:1000" is a uid and gid, not a credential.
			if sm == nil || isAllDigits(sm[2]) || strings.HasPrefix(sm[2], maskToken) {
				return match
			}
			return sm[1] + maskToken
		})
	}
	if !containsAny(lower, secretKeywords) {
		return s
	}
	if strings.Contains(s, "--") {
		s = reFlagValue.ReplaceAllStringFunc(s, func(match string) string {
			sm := reFlagValue.FindStringSubmatch(match)
			// A value that starts with "-" is the next flag ("--password --verbose").
			if sm == nil || (sm[3] != "=" && strings.HasPrefix(sm[4], "-")) || strings.HasPrefix(sm[4], maskToken) {
				return match
			}
			return sm[1] + sm[2] + sm[3] + maskToken
		})
	}
	if strings.IndexByte(s, '=') >= 0 || strings.IndexByte(s, ':') >= 0 {
		s = reSecretKV.ReplaceAllStringFunc(s, func(match string) string {
			sm := reSecretKV.FindStringSubmatch(match)
			if sm == nil || strings.HasPrefix(sm[2], maskToken) { // already masked
				return match
			}
			return sm[1] + maskToken
		})
	}
	return reProse.ReplaceAllStringFunc(s, func(match string) string {
		sm := reProse.FindStringSubmatch(match)
		if sm == nil || strings.HasPrefix(sm[4], maskToken) {
			return match
		}
		val := strings.Trim(sm[4], `"'.,;)]}`)
		if val == "" || proseStop[strings.ToLower(val)] {
			return match
		}
		// "password is X" names a value; a bare "token X" is prose ("token bucket") unless X looks
		// like a password.
		if strings.TrimSpace(sm[3]) == "" && !looksPassword(val) {
			return match
		}
		return sm[1] + sm[2] + sm[3] + maskToken
	})
}

// looksPassword reports whether a word after a bare "password" or "token" is probably its
// value: letters mixed with digits, or with punctuation a word does not have.
func looksPassword(w string) bool {
	if len(w) < 4 {
		return false
	}
	if hasDigit(w) && hasLetter(w) {
		return true
	}
	return strings.ContainsAny(w, "!@#$%^&*+=?~")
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
	if strings.Count(s, ".") >= 3 && hasDigit(s) {
		s = reIPv4.ReplaceAllLiteralString(s, maskIP)
	}
	// An IPv6 address has seven colons or a "::"; a MAC has five. Anything else (a clock time,
	// "a:b") is not one, so the expressions are skipped.
	if n := strings.Count(s, ":"); n >= 2 {
		if n == 5 {
			s = reMAC.ReplaceAllLiteralString(s, maskMAC)
		}
		if n >= 7 || strings.Contains(s, "::") {
			s = maskIPv6(s)
		}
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

// maskHosts masks fully qualified names in one word.
func maskHosts(s string) string {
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
	if len(s) < 20 {
		return s
	}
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
// It scans runs of letters and digits with the same boundary rule as the regular expressions
// it replaces (\b: the neighbours are not letters, digits or '_'), because a regular
// expression per value was the dominant cost of mining.
func maskNumbers(s string) string {
	if !hasDigit(s) {
		return s
	}
	var b strings.Builder
	b.Grow(len(s))
	for i := 0; i < len(s); {
		if !isAlnum(s[i]) {
			b.WriteByte(s[i])
			i++
			continue
		}
		j := i
		for j < len(s) && isAlnum(s[j]) {
			j++
		}
		run := s[i:j]
		prevWord := i > 0 && s[i-1] == '_'
		nextWord := j < len(s) && s[j] == '_'
		switch {
		case prevWord:
			b.WriteString(run)
			i = j
		case len(run) > 2 && run[0] == '0' && (run[1] == 'x' || run[1] == 'X') && isHex(run[2:]) && !nextWord:
			b.WriteString(maskNum)
			i = j
		case len(run) >= 8 && !nextWord && hasDigit(run) && hasLetter(run):
			b.WriteString(maskID)
			i = j
		case run[0] >= '0' && run[0] <= '9':
			k := i
			for k < len(s) && s[k] >= '0' && s[k] <= '9' {
				k++
			}
			for k+1 < len(s) && (s[k] == '.' || s[k] == ':') && s[k+1] >= '0' && s[k+1] <= '9' {
				k++
				for k < len(s) && s[k] >= '0' && s[k] <= '9' {
					k++
				}
			}
			b.WriteString(maskNum)
			// What follows the number inside the run (letters of "5s", "3abc") is copied; the tail
			// of a "1.5s" style number may have run past the run into the next one.
			i = k
		default:
			b.WriteString(run)
			i = j
		}
	}
	return b.String()
}

func isAlnum(c byte) bool {
	return c >= '0' && c <= '9' || c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z'
}

func isHex(s string) bool {
	for i := 0; i < len(s); i++ {
		if c := s[i]; (c < '0' || c > '9') && (c < 'a' || c > 'f') && (c < 'A' || c > 'F') {
			return false
		}
	}
	return s != ""
}

func hasLetter(s string) bool {
	for i := 0; i < len(s); i++ {
		if c := s[i] | 0x20; c >= 'a' && c <= 'z' {
			return true
		}
	}
	return false
}
