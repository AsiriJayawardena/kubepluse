package facts

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"slices"
	"testing"
)

// redactionCases is testdata/redaction-cases.json, which core's parity test also checks.
type redactionCases struct {
	Kebab [][2]string `json:"kebab"`
	Flags []struct {
		In  []string `json:"in"`
		Out []string `json:"out"`
	} `json:"flags"`
	Normalize []struct {
		In  []string `json:"in"`
		Out []string `json:"out"`
	} `json:"normalize"`
	Configs []struct {
		In  json.RawMessage `json:"in"`
		Out json.RawMessage `json:"out"`
	} `json:"configs"`
	Shlex []struct {
		In  string   `json:"in"`
		Out []string `json:"out"`
	} `json:"shlex"`
}

func loadCases(t *testing.T) redactionCases {
	t.Helper()
	b, err := os.ReadFile(filepath.Join("testdata", "redaction-cases.json"))
	if err != nil {
		t.Fatalf("read cases: %v", err)
	}
	var c redactionCases
	if err := json.Unmarshal(b, &c); err != nil {
		t.Fatalf("parse cases: %v", err)
	}
	if len(c.Kebab) == 0 || len(c.Flags) == 0 || len(c.Configs) == 0 || len(c.Shlex) == 0 {
		t.Fatal("redaction-cases.json lost a section")
	}
	return c
}

func TestSharedKebabCases(t *testing.T) {
	for _, tc := range loadCases(t).Kebab {
		if got := kebab(tc[0]); got != tc[1] {
			t.Errorf("kebab(%q) = %q, want %q", tc[0], got, tc[1])
		}
	}
}

func TestSharedFlagCases(t *testing.T) {
	for _, tc := range loadCases(t).Flags {
		got := redactFlags(tc.In)
		if !slices.Equal(got, tc.Out) || got == nil {
			t.Errorf("redactFlags(%q) = %q, want %q", tc.In, got, tc.Out)
		}
		// Redaction is idempotent.
		if again := redactFlags(got); !slices.Equal(again, got) {
			t.Errorf("redactFlags is not idempotent on %q: %q", got, again)
		}
	}
	if redactFlags(nil) != nil {
		t.Error("redactFlags(nil) must stay nil (unknown)")
	}
}

func TestSharedNormalizeCases(t *testing.T) {
	for _, tc := range loadCases(t).Normalize {
		if got := normalizeFlags(tc.In); !slices.Equal(got, tc.Out) {
			t.Errorf("normalizeFlags(%q) = %q, want %q", tc.In, got, tc.Out)
		}
	}
}

func TestSharedConfigCases(t *testing.T) {
	for i, tc := range loadCases(t).Configs {
		in, err := decodeJSON(tc.In)
		if err != nil {
			t.Fatalf("case %d: %v", i, err)
		}
		want, err := decodeJSON(tc.Out)
		if err != nil {
			t.Fatalf("case %d: %v", i, err)
		}
		if got := redactConfig(in); !reflect.DeepEqual(got, want) {
			t.Errorf("case %d: redactConfig =\n%v\nwant\n%v", i, got, want)
		}
	}
}

func TestSharedShlexCases(t *testing.T) {
	for _, tc := range loadCases(t).Shlex {
		got, err := shlexSplit(tc.In)
		switch {
		case tc.Out == nil && err == nil:
			t.Errorf("shlexSplit(%q) = %q, want an error", tc.In, got)
		case tc.Out != nil && err != nil:
			t.Errorf("shlexSplit(%q): %v, want %q", tc.In, err, tc.Out)
		case tc.Out != nil && !slices.Equal(got, tc.Out) && (len(got) > 0 || len(tc.Out) > 0):
			t.Errorf("shlexSplit(%q) = %q, want %q", tc.In, got, tc.Out)
		}
	}
}

func TestIsSensitiveNameAndValue(t *testing.T) {
	names := map[string]bool{
		"tlsPrivateKeyFile": true, "clientCAFile": true, "--oidc-username-claim": true,
		"staticPodURLHeader": true, "cgroupDriver": false, "--secure-port": false, "--authorization-mode": false,
	}
	for name, want := range names {
		if got := isSensitiveName(name); got != want {
			t.Errorf("isSensitiveName(%q) = %v, want %v", name, got, want)
		}
	}
	values := map[string]bool{
		"/etc/kubernetes/pki/ca.crt": true, "https://example.com/a.key": false, Redacted: false,
		"plain": false, "/var/log/monkey": false, "./certs/x.pem": true,
	}
	for v, want := range values {
		if got := isSensitiveValue(v); got != want {
			t.Errorf("isSensitiveValue(%q) = %v, want %v", v, got, want)
		}
	}
}
