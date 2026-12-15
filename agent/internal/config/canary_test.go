package config

import (
	"bytes"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io/fs"
	"log/slog"
	"net/netip"
	"reflect"
	"strings"
	"testing"
)

const (
	testTokenPath = "/var/run/kubepulse/peers-token"
	testToken     = "Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MA"
)

// fakeFiles returns a ReadFile that serves the given files and fs.ErrNotExist otherwise.
func fakeFiles(files map[string]string) func(string) ([]byte, error) {
	return func(path string) ([]byte, error) {
		content, ok := files[path]
		if !ok {
			return nil, fmt.Errorf("open %s: %w", path, fs.ErrNotExist)
		}
		return []byte(content), nil
	}
}

func TestLoadCanary(t *testing.T) {
	hostIP := map[string]string{"HOST_IP": "10.0.0.5"}
	tokenEnv := map[string]string{"KUBEPULSE_PEERS_TOKEN_FILE": testTokenPath}
	probeDefaults := func(c Canary) Canary {
		c.Probes = Probes{CrossNodeEnabled: true, IntervalSeconds: 15, TimeoutMs: 2000}
		c.DNSEnabled, c.DNSNames, c.LargePayloadEnabled = true, []string{DefaultDNSNames}, true
		return c
	}
	defaults := probeDefaults(Canary{
		Port:              DefaultCanaryPort,
		LargePayloadBytes: DefaultLargePayloadBytes,
		HostIP:            netip.MustParseAddr("10.0.0.5"),
		LogLevel:          slog.LevelInfo,
	})
	with := func(f func(*Canary)) Canary {
		c := defaults
		f(&c)
		return c
	}

	tests := []struct {
		name    string
		env     map[string]string
		args    []string
		files   map[string]string
		want    Canary
		wantErr []string
	}{
		{name: "defaults with host IP", env: hostIP, want: defaults},
		{
			name: "environment",
			env: map[string]string{
				"HOST_IP": "fd00::5", "KUBEPULSE_CANARY_PORT": "9090",
				"KUBEPULSE_LARGE_PAYLOAD_BYTES": "9000", "KUBEPULSE_LOG_LEVEL": "error",
			},
			want: probeDefaults(Canary{Port: 9090, LargePayloadBytes: 9000, HostIP: netip.MustParseAddr("fd00::5"), LogLevel: slog.LevelError}),
		},
		{
			name: "flags override environment",
			env:  map[string]string{"HOST_IP": "10.0.0.9", "KUBEPULSE_CANARY_PORT": "9090"},
			args: []string{"--host-ip=10.0.0.5", "--port=8081"},
			want: with(func(c *Canary) { c.Port = 8081 }),
		},
		{
			name: "IPv4-mapped host IP is unmapped",
			env:  map[string]string{"HOST_IP": "::ffff:10.0.0.5"},
			want: defaults,
		},
		{
			name:  "token instead of host IP; surrounding whitespace trimmed",
			env:   tokenEnv,
			files: map[string]string{testTokenPath: "  " + testToken + "\n"},
			want: probeDefaults(Canary{
				Port: DefaultCanaryPort, LargePayloadBytes: DefaultLargePayloadBytes, LogLevel: slog.LevelInfo,
				PeersTokenFile: testTokenPath, PeersToken: Secret(testToken),
			}),
		},
		{
			name:  "token and host IP",
			env:   map[string]string{"HOST_IP": "10.0.0.5", "KUBEPULSE_PEERS_TOKEN_FILE": testTokenPath},
			files: map[string]string{testTokenPath: testToken},
			want:  with(func(c *Canary) { c.PeersTokenFile, c.PeersToken = testTokenPath, Secret(testToken) }),
		},
		{name: "neither host IP nor token", wantErr: []string{"needs HOST_IP", "neither is set"}},
		{name: "host IP not an IP", env: map[string]string{"HOST_IP": "node-1"}, wantErr: []string{`host IP "node-1" is not an IP literal`}},
		{name: "host IP unspecified", env: map[string]string{"HOST_IP": "0.0.0.0"}, wantErr: []string{"not a unicast address"}},
		{name: "host IP multicast", env: map[string]string{"HOST_IP": "ff02::1"}, wantErr: []string{"not a unicast address"}},
		{name: "host IP with zone", env: map[string]string{"HOST_IP": "fe80::1%eth0"}, wantErr: []string{"without a zone"}},
		{name: "token file missing", env: tokenEnv, wantErr: []string{"read peers token file", "file does not exist"}},
		{name: "token file empty", env: tokenEnv, files: map[string]string{testTokenPath: "\n"}, wantErr: []string{"shorter than 16 bytes"}},
		{name: "token too short", env: tokenEnv, files: map[string]string{testTokenPath: "short-token"}, wantErr: []string{"shorter than 16 bytes"}},
		{
			name:    "token with inner space",
			env:     tokenEnv,
			files:   map[string]string{testTokenPath: "abcdefgh ijklmnopq"},
			wantErr: []string{"visible ASCII"},
		},
		{name: "port zero", env: hostIP, args: []string{"--port=0"}, wantErr: []string{"port 0 is outside 1-65535"}},
		{name: "port too high", env: hostIP, args: []string{"--port=65536"}, wantErr: []string{"port 65536 is outside 1-65535"}},
		{name: "port not a number", env: map[string]string{"HOST_IP": "10.0.0.5", "KUBEPULSE_CANARY_PORT": "http"}, wantErr: []string{"is not an integer"}},
		{name: "large payload zero", env: hostIP, args: []string{"--large-payload-bytes=0"}, wantErr: []string{"large payload of 0 bytes"}},
		{
			name: "large payload at the cap",
			env:  hostIP,
			args: []string{fmt.Sprintf("--large-payload-bytes=%d", MaxLargePayloadBytes)},
			want: with(func(c *Canary) { c.LargePayloadBytes = MaxLargePayloadBytes }),
		},
		{
			name:    "large payload above the cap",
			env:     hostIP,
			args:    []string{fmt.Sprintf("--large-payload-bytes=%d", MaxLargePayloadBytes+1)},
			wantErr: []string{"is outside 1-1048576"},
		},
		{
			name: "probe settings",
			env: map[string]string{
				"HOST_IP": "10.0.0.5", "NODE_NAME": "worker-1",
				"KUBEPULSE_PROBE_INTERVAL_SECONDS": "30", "KUBEPULSE_PROBE_TIMEOUT_MS": "750",
				"KUBEPULSE_PROBE_CROSS_NODE_ENABLED": "false", "KUBEPULSE_PROBE_LARGE_PAYLOAD_ENABLED": "false",
				"KUBEPULSE_PROBE_DNS_NAMES": " kubernetes.default.svc.cluster.local. , ,example.internal ",
			},
			want: with(func(c *Canary) {
				c.NodeName = "worker-1"
				c.Probes = Probes{IntervalSeconds: 30, TimeoutMs: 750}
				c.LargePayloadEnabled = false
				c.DNSNames = []string{"kubernetes.default.svc.cluster.local.", "example.internal"}
			}),
		},
		{
			name: "DNS off with no names",
			env:  map[string]string{"HOST_IP": "10.0.0.5", "KUBEPULSE_PROBE_DNS_ENABLED": "false", "KUBEPULSE_PROBE_DNS_NAMES": ","},
			want: with(func(c *Canary) { c.DNSEnabled, c.DNSNames = false, nil }),
		},
		{name: "DNS on with no names", env: hostIP, args: []string{"--probe-dns-names= , "}, wantErr: []string{"no DNS names"}},
		{
			name:    "too many DNS names",
			env:     hostIP,
			args:    []string{"--probe-dns-names=" + strings.TrimSuffix(strings.Repeat("a.example,", 33), ",")},
			wantErr: []string{"33 DNS names exceed the limit of 32"},
		},
		{name: "DNS name too long", env: hostIP, args: []string{"--probe-dns-names=" + strings.Repeat("a", 254)}, wantErr: []string{"exceeds 253"}},
		{name: "probe interval too long", env: hostIP, args: []string{"--probe-interval-seconds=3601"}, wantErr: []string{"probe interval 3601s"}},
		{name: "node name invalid", env: map[string]string{"HOST_IP": "10.0.0.5", "NODE_NAME": "Worker_1"}, wantErr: []string{"DNS-1123 subdomain"}},
		{name: "log level unknown", env: hostIP, args: []string{"--log-level=trace"}, wantErr: []string{`log level "trace"`}},
		{name: "positional argument", env: hostIP, args: []string{"serve"}, wantErr: []string{"unexpected arguments"}},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			got, err := LoadCanary(Source{Args: tc.args, Getenv: fakeEnv(tc.env), ReadFile: fakeFiles(tc.files)})
			if len(tc.wantErr) > 0 {
				if err == nil {
					t.Fatalf("LoadCanary succeeded with %+v, want an error", got)
				}
				for _, want := range tc.wantErr {
					if !strings.Contains(err.Error(), want) {
						t.Errorf("error %q does not contain %q", err, want)
					}
				}
				for _, content := range tc.files {
					if tok := strings.TrimSpace(content); tok != "" && strings.Contains(err.Error(), tok) {
						t.Errorf("error %q reveals the token", err)
					}
				}
				return
			}
			if err != nil {
				t.Fatalf("LoadCanary: %v", err)
			}
			if !reflect.DeepEqual(got, tc.want) {
				t.Fatalf("LoadCanary:\n got %+v\nwant %+v", got, tc.want)
			}
		})
	}
}

func TestLoadCanaryHelp(t *testing.T) {
	var out bytes.Buffer
	_, err := LoadCanary(Source{Args: []string{"--help"}, Output: &out})
	if !errors.Is(err, flag.ErrHelp) {
		t.Fatalf("err = %v, want flag.ErrHelp", err)
	}
	if !strings.Contains(out.String(), "[env HOST_IP]") {
		t.Errorf("usage does not mention HOST_IP:\n%s", out.String())
	}
}

func TestReadPeersToken(t *testing.T) {
	files := fakeFiles(map[string]string{
		"/ok":    "\n" + testToken + "  \n",
		"/short": "tooshort",
		"/space": "abcdefgh ijklmnopq",
		"/big":   strings.Repeat("a", 4097),
	})
	tok, err := ReadPeersToken(files, "/ok")
	if err != nil || tok.Value() != testToken {
		t.Fatalf("ReadPeersToken = %v, %v", tok, err)
	}
	for path, want := range map[string]string{
		"/missing": "file does not exist",
		"/short":   "shorter than 16 bytes",
		"/space":   "visible ASCII",
		"/big":     "larger than 4096 bytes",
	} {
		_, err := ReadPeersToken(files, path)
		if err == nil || !strings.Contains(err.Error(), want) {
			t.Errorf("ReadPeersToken(%s) error %v, want %q", path, err, want)
		}
	}
}

func TestCanaryNeverRevealsToken(t *testing.T) {
	c, err := LoadCanary(Source{
		Getenv:   fakeEnv(map[string]string{"KUBEPULSE_PEERS_TOKEN_FILE": testTokenPath}),
		ReadFile: fakeFiles(map[string]string{testTokenPath: testToken}),
	})
	if err != nil {
		t.Fatalf("LoadCanary: %v", err)
	}
	if c.PeersToken.Value() != testToken {
		t.Fatalf("Value() does not return the token")
	}
	if c.PeersAuth() != "token" {
		t.Fatalf("PeersAuth = %q, want token", c.PeersAuth())
	}

	var logs bytes.Buffer
	logger := slog.New(slog.NewJSONHandler(&logs, nil))
	logger.Info("config", "canary", c, "token", c.PeersToken)
	slog.New(slog.NewTextHandler(&logs, nil)).Info("config", "canary", c, "token", c.PeersToken)
	asJSON, err := json.Marshal(c)
	if err != nil {
		t.Fatalf("json.Marshal: %v", err)
	}
	renderings := map[string]string{
		"%v":   fmt.Sprintf("%v", c),
		"%+v":  fmt.Sprintf("%+v", c),
		"%#v":  fmt.Sprintf("%#v", c),
		"%s":   fmt.Sprint(c.PeersToken),
		"json": string(asJSON),
		"slog": logs.String(),
	}
	for how, text := range renderings {
		if strings.Contains(text, testToken) {
			t.Errorf("%s rendering reveals the token: %s", how, text)
		}
	}
	if !strings.Contains(logs.String(), `"peersAuth":"token"`) {
		t.Errorf("slog output lacks peersAuth: %s", logs.String())
	}
}
