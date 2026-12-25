package facts

import (
	"regexp"
	"slices"
	"strings"
	"unicode"
)

// This file ports the flag and config redaction of core/kubepulse/snapshot/nodefacts.py
// (redact_flag, redact_flags, redact_flag_files, redact_config, normalize_flags and their
// helpers). The two must agree on every input; testdata/redaction-cases.json is checked by both
// languages (redact_test.go here and core/tests/testbed/test_agent_nodefacts_parity.py).
//
// Python regular expressions are translated to RE2 as follows: Python's `$` (without MULTILINE)
// also matches before a final newline, so it becomes `\n?$` here, where `$` matches only at the
// end of the text. The camel-case splitter uses a lookahead that RE2 lacks, so camelWords
// implements the same scan by hand.

// Redacted replaces sensitive values (formats.REDACTED in core).
const Redacted = "<redacted>"

// sensitiveSegments are name segments (split on - and .) that mark a sensitive value.
var sensitiveSegments = map[string]bool{
	"key": true, "keys": true, "keyfile": true,
	"cert": true, "certs": true, "certfile": true, "certificate": true, "certificates": true,
	"cafile": true,
	"token":  true, "tokens": true,
	"password": true, "passwd": true, "pwd": true, "pass": true,
	"apikey": true, "apikeys": true, "apikeyfile": true,
	"secret": true, "secrets": true,
	"credential": true, "credentials": true,
	"kubeconfig": true,
	"header":     true, "headers": true,
}

var (
	sensitiveNameRE = regexp.MustCompile(
		`(^oidc-)|((^|-)ca-file\n?$)|((^|-)ca-cert)|(auth-file\n?$)|(encryption-provider-config)|(webhook-config-file\n?$)`)
	sensitivePathRE = regexp.MustCompile(`(?i)(` +
		`\.(key|pem|crt|cer|der|csr|p12|pfx|jks|keystore|token|jwt|kubeconfig)\n?$` +
		`|(^|/)pki(/|\n?$)` +
		`|(^|/)secrets?(/|\n?$)` +
		`|(^|/)serviceaccount(/|\n?$)` +
		`|(^|/)[^/]*(token|kubeconfig|password|passwd|credential|secret)[^/]*\n?$` +
		`|(^|/)([^/]*[-_.])?key([-_.][^/]*)?\n?$` +
		`)`)
	jwtRE         = regexp.MustCompile(`eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.`)
	nameSegmentRE = regexp.MustCompile(`[-.]`)
)

// kebab turns a flag or config key name into lower kebab case: `--tls-private-key-file` and
// `tlsPrivateKeyFile` both become `tls-private-key-file`.
func kebab(name string) string {
	name = strings.TrimLeft(name, "-")
	if strings.IndexFunc(name, unicode.IsUpper) >= 0 {
		name = strings.Join(camelWords(name), "-")
	}
	return strings.ReplaceAll(strings.ToLower(name), "_", "-")
}

// camelWords returns what Python's
// re.findall(r"[A-Z]+(?=[A-Z][a-z0-9]|$|[^A-Za-z0-9])|[A-Z]?[a-z0-9]+|[A-Z]+", s) returns.
// Characters outside [A-Za-z0-9] separate words and are dropped.
func camelWords(s string) []string {
	var out []string
	n := len(s)
	for i := 0; i < n; {
		switch c := s[i]; {
		case isUpper(c):
			j := i
			for j < n && isUpper(s[j]) {
				j++
			}
			switch {
			case j == n || !isLowerOrDigit(s[j]):
				// An upper-case run before the end or a separator.
				out = append(out, s[i:j])
				i = j
			case j-i >= 2:
				// "CAFile": the run minus its last letter, which starts the next word.
				out = append(out, s[i:j-1])
				i = j - 1
			default:
				// One capital followed by lower case or digits: "File".
				k := j
				for k < n && isLowerOrDigit(s[k]) {
					k++
				}
				out = append(out, s[i:k])
				i = k
			}
		case isLowerOrDigit(c):
			k := i
			for k < n && isLowerOrDigit(s[k]) {
				k++
			}
			out = append(out, s[i:k])
			i = k
		default:
			i++
		}
	}
	return out
}

func isUpper(c byte) bool        { return c >= 'A' && c <= 'Z' }
func isLowerOrDigit(c byte) bool { return (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') }

// isSensitiveName reports whether a flag or config key name says its value is a key, cert,
// token or other secret.
func isSensitiveName(name string) bool {
	k := kebab(name)
	if sensitiveNameRE.MatchString(k) {
		return true
	}
	return slices.ContainsFunc(nameSegmentRE.Split(k, -1), func(seg string) bool { return sensitiveSegments[seg] })
}

func isPathLike(value string) bool {
	if strings.Contains(value, "://") && !strings.HasPrefix(value, "file://") {
		return false
	}
	for _, p := range []string{"/", "./", "../", "~/", "file://"} {
		if strings.HasPrefix(value, p) {
			return true
		}
	}
	return strings.Contains(value, "/") || strings.Contains(value, `\`)
}

// isSensitiveValue reports whether a value is a path to a key, cert or token file, or looks
// like a JWT.
func isSensitiveValue(value string) bool {
	if value == Redacted {
		return false
	}
	if jwtRE.MatchString(value) {
		return true
	}
	for _, part := range strings.Split(value, ",") {
		part = strings.ReplaceAll(pyStrip(part), `\`, "/")
		if part != "" && isPathLike(part) && sensitivePathRE.MatchString(strings.TrimRight(part, "/")) {
			return true
		}
	}
	return false
}

// pyStrip trims what Python's str.strip() trims: Unicode white space plus the ASCII file, group,
// record and unit separators.
func pyStrip(s string) string {
	return strings.TrimFunc(s, func(r rune) bool { return unicode.IsSpace(r) || (r >= 0x1c && r <= 0x1f) })
}

// redactFlag redacts one `--name=value` item. Boolean flags and harmless values are unchanged.
func redactFlag(flag string) string {
	if !strings.HasPrefix(flag, "-") {
		if isSensitiveValue(flag) {
			return Redacted
		}
		return flag
	}
	name, value, found := strings.Cut(flag, "=")
	if !found {
		return flag
	}
	if value != Redacted && (isSensitiveName(name) || isSensitiveValue(value)) {
		return name + "=" + Redacted
	}
	return flag
}

// redactFlags redacts a flag list, handling both `--name=value` and the two-item `--name value`
// form. The result is never nil when flags is not nil.
func redactFlags(flags []string) []string {
	if flags == nil {
		return nil
	}
	out := make([]string, 0, len(flags))
	for i, item := range flags {
		if i > 0 && !strings.HasPrefix(item, "-") {
			prev := flags[i-1]
			if strings.HasPrefix(prev, "-") && !strings.Contains(prev, "=") && isSensitiveName(prev) {
				out = append(out, Redacted)
				continue
			}
		}
		out = append(out, redactFlag(item))
	}
	return out
}

// redactFlagFiles redacts the kubelet.flag_files items with redactFlags, the rule kubelet.flags
// gets (redact_flag_files in core). The items' flags are redacted as one list and cut back at the
// same places: for flags that start with `-` (all the collector keeps) that is the same as
// redacting each item alone, and it keeps the items equal to the redacted kubelet.flags even when
// a value opens an item right after a sensitive two-item flag ending the one before. Items' flags
// are never nil; nil stays nil.
func redactFlagFiles(items []FlagFile) []FlagFile {
	if items == nil {
		return nil
	}
	joined := []string{}
	for _, item := range items {
		joined = append(joined, item.Flags...)
	}
	redacted := redactFlags(joined)
	out := make([]FlagFile, len(items))
	start := 0
	for i, item := range items {
		end := start + len(item.Flags)
		item.Flags = slices.Clip(redacted[start:end])
		out[i] = item
		start = end
	}
	return out
}

// redactConfig returns a redacted copy of a config tree. Booleans and numbers stay.
func redactConfig(value any) any {
	switch v := value.(type) {
	case map[string]any:
		out := make(map[string]any, len(v))
		for key, child := range v {
			if isSensitiveName(key) {
				out[key] = redactAllStrings(child)
			} else {
				out[key] = redactConfig(child)
			}
		}
		return out
	case []any:
		out := make([]any, len(v))
		for i, child := range v {
			out[i] = redactConfig(child)
		}
		return out
	case string:
		if isSensitiveValue(v) {
			return Redacted
		}
		return v
	default:
		return value
	}
}

func redactAllStrings(value any) any {
	switch v := value.(type) {
	case string:
		return Redacted
	case map[string]any:
		out := make(map[string]any, len(v))
		for key, child := range v {
			out[key] = redactAllStrings(child)
		}
		return out
	case []any:
		out := make([]any, len(v))
		for i, child := range v {
			out[i] = redactAllStrings(child)
		}
		return out
	default:
		return value
	}
}

// normalizeFlags joins the two-item `--name value` form into `--name=value`: a token that does
// not start with `-` directly after a flag without `=` is taken as that flag's value.
func normalizeFlags(tokens []string) []string {
	out := make([]string, 0, len(tokens))
	for _, tok := range tokens {
		if n := len(out); n > 0 && !strings.HasPrefix(tok, "-") &&
			strings.HasPrefix(out[n-1], "-") && !strings.Contains(out[n-1], "=") {
			out[n-1] += "=" + tok
			continue
		}
		out = append(out, tok)
	}
	return out
}
