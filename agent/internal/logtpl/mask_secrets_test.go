package logtpl

import (
	"strings"
	"testing"
)

// flagSegments are the sensitive segments a "--<segment> <value>" flag is masked for (the
// credential words of core's redaction plus the shared NodeFacts list).
var flagSegments = []string{
	"password", "passwd", "passphrase", "pwd", "pass", "secret", "secrets", "token", "tokens",
	"api-key", "api_key", "apikey", "apikeys", "apikeyfile", "access-key", "secret-key", "client-secret",
	"credential", "credentials", "private-key", "key", "keys", "keyfile",
}

// credentialLeaks are lines whose secret must not survive, in the forms the review found.
var credentialLeaks = []struct{ name, line, secret string }{
	{"flag space", "exec app --password hunter2 --verbose", "hunter2"},
	{"flag equals", "exec app --token=abc123", "abc123"},
	{"flag api-key space", "exec app --api-key abc", "abc"},
	{"flag quoted value", `exec app --password "pa ss"`, "pa ss"},
	{"flag prefixed", "exec app --db-password s3kr1t", "s3kr1t"},
	{"flag suffixed", "exec app --token-value zzzqqq", "zzzqqq"},
	{"flag file form", "exec app --password-file /run/secrets/pw", "/run/secrets/pw"},
	{"prose is", "the password is hunter", "hunter"},
	{"prose is digits", "password is hunter2", "hunter2"},
	{"prose token word", "token abc123def", "abc123def"},
	{"prose colon", "password: swordfish", "swordfish"},
	{"prose secret was", "secret was Zx9qLm", "Zx9qLm"},
	{"curl -u", "curl -u admin:s3cretpw https://x/y", "s3cretpw"},
	{"curl --user", "curl --user admin:letmein https://x/y", "letmein"},
	{"url userinfo", "pull https://bob:hunter2@registry.example.com/x", "hunter2"},
	{"bare userinfo", "git clone bob:hunter2@host/repo", "hunter2"},
	{"basic letters only", "Authorization: Basic YWRtaW46c2VjcmV0", "YWRtaW46c2VjcmV0"},
	{"basic lower letters", "authorization: basic dXNlcmFkbWluc2VjcmV0cGFzc3dvcmQ", "dXNlcmFkbWluc2VjcmV0cGFzc3dvcmQ"},
	{"basic json", `{"Authorization":"Basic YWRtaW46c2VjcmV0"}`, "YWRtaW46c2VjcmV0"},
	{"bearer opaque", "Authorization: Bearer opaquetokenvalue", "opaquetokenvalue"},
	{"bearer alone", "got Bearer abcdefghij", "abcdefghij"},
}

// credentialKept are ordinary lines that must come out unchanged.
var credentialKept = []string{
	"password policy updated",
	"token bucket refilled",
	"token is expired",
	"password is required",
	"password is incorrect",
	"the secret is missing",
	"basic authentication is disabled",
	"token refreshed",
	"secret mounted",
	"exec app --password",
	"exec app --password --verbose",
	"exec app --keyboard us",
	"exec app --passthrough true",
	"exec app --bypass yes",
	"docker run -u 1000:1000 busybox",
	"started at 10:11:12",
	"mail user@example",
	"error:disk full",
	"api key rotation scheduled",
}

func tokensOnly() *Masker { return NewMasker([]string{classTokens}, "") }

func TestMaskCredentialForms(t *testing.T) {
	m := tokensOnly()
	for _, tc := range credentialLeaks {
		t.Run(tc.name, func(t *testing.T) {
			got := m.Mask(tc.line)
			if strings.Contains(got, tc.secret) {
				t.Errorf("Mask(%q) = %q still contains %q", tc.line, got, tc.secret)
			}
			if !strings.Contains(got, maskToken) {
				t.Errorf("Mask(%q) = %q has no %s", tc.line, got, maskToken)
			}
			if again := m.Mask(got); again != got {
				t.Errorf("not idempotent: %q then %q", got, again)
			}
		})
	}
}

func TestMaskCredentialForms_AllClasses(t *testing.T) {
	m := NewMasker(allClasses, "worker-1")
	for _, tc := range credentialLeaks {
		if got := m.Mask(tc.line); strings.Contains(got, tc.secret) {
			t.Errorf("%s: Mask(%q) = %q still contains %q", tc.name, tc.line, got, tc.secret)
		}
	}
}

func TestMaskCredentialNegatives(t *testing.T) {
	m := tokensOnly()
	for _, line := range credentialKept {
		if got := m.Mask(line); got != line {
			t.Errorf("Mask(%q) = %q, want it unchanged", line, got)
		}
	}
}

// TestMaskFlagSegmentTable masks the value of "--<segment> <value>" and "--<segment>=<value>" for
// every sensitive segment, with the flag name alone and with a prefix.
func TestMaskFlagSegmentTable(t *testing.T) {
	m := tokensOnly()
	for _, seg := range flagSegments {
		for _, name := range []string{"--" + seg, "--db-" + seg} {
			for _, sep := range []string{" ", "="} {
				line := "run " + name + sep + "v4lueXYZ end"
				got := m.Mask(line)
				if strings.Contains(got, "v4lueXYZ") || !strings.Contains(got, name) {
					t.Errorf("Mask(%q) = %q", line, got)
				}
			}
		}
	}
}

// TestMaskNoLeakCredentialProperty wraps every credential case in the surroundings logs use.
func TestMaskNoLeakCredentialProperty(t *testing.T) {
	m := tokensOnly()
	prefixes := []string{"", "error: ", `{"msg":"`, "msg=", "[WARN] ", "(", "'"}
	suffixes := []string{"", ".", ",", ")", " failed", "]"}
	for _, tc := range credentialLeaks {
		for _, p := range prefixes {
			for _, s := range suffixes {
				in := p + tc.line + s
				if got := m.Mask(in); strings.Contains(got, tc.secret) {
					t.Errorf("%s: Mask(%q) = %q contains %q", tc.name, in, got, tc.secret)
				}
			}
		}
	}
	// no negative case gains a placeholder in any of those surroundings either
	for _, line := range credentialKept {
		for _, p := range prefixes[:3] {
			in := p + line
			if got := m.Mask(in); got != in {
				t.Errorf("Mask(%q) = %q, want it unchanged", in, got)
			}
		}
	}
}
