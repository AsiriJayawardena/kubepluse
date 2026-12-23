package config

import (
	"bytes"
	"errors"
	"flag"
	"log/slog"
	"maps"
	"net/netip"
	"reflect"
	"strings"
	"testing"
	"time"
)

func fakeEnv(vars map[string]string) func(string) string {
	return func(key string) string { return vars[key] }
}

func TestLoadAgent(t *testing.T) {
	defaults := Agent{
		NodeName:         "worker-1",
		PodNamespace:     DefaultPodNamespace,
		HeartbeatSeconds: DefaultHeartbeatSeconds,
		ReportSeconds:    DefaultReportSeconds,
		MetricsAddr:      DefaultMetricsAddr,
		LogLevel:         slog.LevelInfo,

		HostRoot:               DefaultHostRoot,
		FactsIntervalMinutes:   DefaultFactsIntervalMinutes,
		FactsReadKubeletConfig: true,
		FactsReadStaticPods:    true,

		StateDir:       DefaultStateDir,
		CanaryEnabled:  true,
		CanaryPort:     DefaultCanaryPort,
		CanarySelector: DefaultCanarySelector,
		Probes:         Probes{CrossNodeEnabled: true, IntervalSeconds: 15, TimeoutMs: 2000},
		LogTemplates: LogTemplates{
			Paths: []string{"/var/log/pods"}, MaxTemplatesPerContainer: 500, SimilarityThreshold: 0.5, Depth: 4,
			Redact:            []string{"ips", "hostnames", "uuids", "numbers", "emails", "tokens"},
			MaxLinesPerSecond: 1000, MaxOpenFiles: 256,
		},
		LargeCluster: LargeCluster{Mode: "auto", AutoThresholdNodes: 500, MaxLeaseWritesPerSecond: 100, SameZonePeers: 16, CrossZonePeers: 16},
	}
	with := func(f func(*Agent)) Agent {
		a := defaults
		f(&a)
		return a
	}
	node := map[string]string{"NODE_NAME": "worker-1"}

	tests := []struct {
		name     string
		env      map[string]string
		args     []string
		want     Agent
		wantErr  []string // substrings that must all appear in the error
		noHostIP bool     // do not inject HOST_IP; the case sets it or tests its absence
	}{
		{name: "defaults", env: node, want: defaults},
		{
			name: "environment",
			env: map[string]string{
				"NODE_NAME":                   "ip-10-0-0-5.ec2.internal",
				"POD_NAMESPACE":               "monitoring",
				"KUBEPULSE_HEARTBEAT_SECONDS": "5",
				"KUBEPULSE_REPORT_SECONDS":    " 30 ",
				"KUBEPULSE_METRICS_ADDR":      "[::1]:9470",
				"KUBEPULSE_LOG_LEVEL":         "DEBUG",

				"KUBEPULSE_HOST_ROOT":                 "/hostfs",
				"KUBEPULSE_FACTS_INTERVAL_MINUTES":    "30",
				"KUBEPULSE_FACTS_READ_KUBELET_CONFIG": "false",
				"KUBEPULSE_FACTS_READ_STATIC_PODS":    "0",

				"KUBEPULSE_STATE_DIR":                "/var/lib/kp",
				"KUBEPULSE_CANARY_ENABLED":           "false",
				"KUBEPULSE_CANARY_PORT":              "9090",
				"KUBEPULSE_CANARY_SELECTOR":          "app=canary,tier in (a,b)",
				"KUBEPULSE_PEERS_TOKEN_FILE":         "/etc/kubepulse/peers/token",
				"KUBEPULSE_PROBE_CROSS_NODE_ENABLED": "false",
				"KUBEPULSE_PROBE_INTERVAL_SECONDS":   "30",
				"KUBEPULSE_PROBE_TIMEOUT_MS":         "500",
			},
			want: Agent{
				NodeName: "ip-10-0-0-5.ec2.internal", PodNamespace: "monitoring",
				HeartbeatSeconds: 5, ReportSeconds: 30, MetricsAddr: "[::1]:9470", LogLevel: slog.LevelDebug,
				HostRoot: "/hostfs", FactsIntervalMinutes: 30,
				StateDir: "/var/lib/kp", CanaryPort: 9090, CanarySelector: "app=canary,tier in (a,b)",
				PeersTokenFile: "/etc/kubepulse/peers/token",
				Probes:         Probes{IntervalSeconds: 30, TimeoutMs: 500},
				LogTemplates:   defaults.LogTemplates,
				LargeCluster:   defaults.LargeCluster,
			},
		},
		{
			name: "large-cluster mode from the environment",
			env: map[string]string{
				"NODE_NAME":               "worker-1",
				"KUBEPULSE_LARGE_CLUSTER": "on",
				"KUBEPULSE_LARGE_CLUSTER_AUTO_THRESHOLD_NODES":        "2000",
				"KUBEPULSE_LARGE_CLUSTER_MAX_LEASE_WRITES_PER_SECOND": "50",
				"KUBEPULSE_LARGE_CLUSTER_SAME_ZONE_PEERS":             "8",
				"KUBEPULSE_LARGE_CLUSTER_CROSS_ZONE_PEERS":            "24",
			},
			want: with(func(a *Agent) {
				a.LargeCluster = LargeCluster{Mode: "on", AutoThresholdNodes: 2000, MaxLeaseWritesPerSecond: 50, SameZonePeers: 8, CrossZonePeers: 24}
			}),
		},
		{
			name: "large-cluster bounds equal the chart schema's",
			env:  node,
			args: []string{"--large-cluster=off", "--large-cluster-auto-threshold-nodes=100000", "--large-cluster-max-lease-writes-per-second=10000",
				"--large-cluster-same-zone-peers=256", "--large-cluster-cross-zone-peers=1"},
			want: with(func(a *Agent) {
				a.LargeCluster = LargeCluster{Mode: "off", AutoThresholdNodes: 100000, MaxLeaseWritesPerSecond: 10000, SameZonePeers: 256, CrossZonePeers: 1}
			}),
		},
		{name: "large-cluster mode unknown", env: node, args: []string{"--large-cluster=yes"}, wantErr: []string{`large-cluster mode "yes"`}},
		{
			name: "large-cluster settings out of bounds",
			env:  node,
			args: []string{"--large-cluster-auto-threshold-nodes=9", "--large-cluster-max-lease-writes-per-second=0",
				"--large-cluster-same-zone-peers=0", "--large-cluster-cross-zone-peers=257"},
			wantErr: []string{"auto threshold 9 nodes", "max lease writes 0/s", "same-zone peers 0", "cross-zone peers 257"},
		},
		{
			name: "log templates from the environment",
			env: map[string]string{
				"NODE_NAME":                                    "worker-1",
				"KUBEPULSE_LOGTPL_ENABLED":                     "true",
				"KUBEPULSE_LOGTPL_PATHS":                       "/var/log/pods, /var/log/extra",
				"KUBEPULSE_LOGTPL_MAX_TEMPLATES_PER_CONTAINER": "50",
				"KUBEPULSE_LOGTPL_SIMILARITY_THRESHOLD":        "0.7",
				"KUBEPULSE_LOGTPL_DEPTH":                       "5",
				"KUBEPULSE_LOGTPL_REDACT":                      "ips,tokens",
				"KUBEPULSE_LOGTPL_MAX_LINES_PER_SECOND":        "200",
				"KUBEPULSE_LOGTPL_MAX_OPEN_FILES":              "64",
			},
			want: with(func(a *Agent) {
				a.LogTemplates = LogTemplates{
					Enabled: true, Paths: []string{"/var/log/pods", "/var/log/extra"}, MaxTemplatesPerContainer: 50,
					SimilarityThreshold: 0.7, Depth: 5, Redact: []string{"ips", "tokens"}, MaxLinesPerSecond: 200, MaxOpenFiles: 64,
				}
			}),
		},
		{
			name: "remote-write address from the environment",
			env: map[string]string{
				"NODE_NAME":                           "worker-1",
				"KUBEPULSE_REMOTE_WRITE_ADDRESS_FILE": "/run/kubepulse/otelcol/remote-write-url",
				"KUBEPULSE_REMOTE_WRITE_SERVICE":      "kubepulse-system/kubepulse-vm",
			},
			want: with(func(a *Agent) {
				a.RemoteWriteAddressFile, a.RemoteWriteService = "/run/kubepulse/otelcol/remote-write-url", "kubepulse-system/kubepulse-vm"
			}),
		},
		{name: "remote-write address file alone", env: node, args: []string{"--remote-write-address-file=/run/x/url"},
			want: with(func(a *Agent) { a.RemoteWriteAddressFile = "/run/x/url" })},
		{name: "remote-write address file relative", env: node, args: []string{"--remote-write-address-file=url"},
			wantErr: []string{"remote-write address file", "clean absolute path"}},
		{name: "remote-write service without the file", env: node, args: []string{"--remote-write-service=kubepulse-system/kubepulse-vm"},
			wantErr: []string{"without a remote-write address file"}},
		{name: "remote-write service without a namespace", env: node,
			args:    []string{"--remote-write-address-file=/run/x/url", "--remote-write-service=kubepulse-vm"},
			wantErr: []string{`remote-write service "kubepulse-vm"`, "<namespace>/<name>"}},
		{name: "remote-write service name invalid", env: node,
			args:    []string{"--remote-write-address-file=/run/x/url", "--remote-write-service=kubepulse-system/VM.svc"},
			wantErr: []string{"name must be a DNS-1123 label"}},
		{name: "log template path outside /var/log", env: node, args: []string{"--logtpl-enabled", "--logtpl-paths=/etc"}, wantErr: []string{"under /var/log/"}},
		{name: "log template path unclean", env: node, args: []string{"--logtpl-enabled", "--logtpl-paths=/var/log/../etc"}, wantErr: []string{"clean absolute path"}},
		{name: "log template threshold zero", env: node, args: []string{"--logtpl-enabled", "--logtpl-similarity-threshold=0"}, wantErr: []string{"above 0"}},
		{name: "log template threshold not a number", env: node, args: []string{"--logtpl-similarity-threshold=high"}, wantErr: []string{"is not a number"}},
		{name: "log template depth", env: node, args: []string{"--logtpl-enabled", "--logtpl-depth=2"}, wantErr: []string{"depth 2 is outside 3-16"}},
		{name: "log template redact class", env: node, args: []string{"--logtpl-enabled", "--logtpl-redact=ips,passwords"}, wantErr: []string{`"passwords"`}},
		{name: "log template caps", env: node, args: []string{"--logtpl-enabled", "--logtpl-max-lines-per-second=0", "--logtpl-max-open-files=5000"},
			wantErr: []string{"line cap 0/s", "open-file cap 5000"}},
		{name: "log template settings are not checked while off", env: node, args: []string{"--logtpl-depth=1"},
			want: with(func(a *Agent) { a.LogTemplates.Depth = 1 })},
		{
			name: "probe bounds equal the chart schema's",
			env:  node,
			args: []string{"--probe-interval-seconds=3600", "--probe-timeout-ms=60000"},
			want: with(func(a *Agent) { a.Probes.IntervalSeconds, a.Probes.TimeoutMs = 3600, 60000 }),
		},
		{name: "probe interval zero", env: node, args: []string{"--probe-interval-seconds=0"}, wantErr: []string{"probe interval 0s is outside 1-3600s"}},
		{name: "probe timeout too long", env: node, args: []string{"--probe-timeout-ms=60001"}, wantErr: []string{"probe timeout 60001ms is outside"}},
		{name: "canary port zero", env: node, args: []string{"--canary-port=0"}, wantErr: []string{"canary port 0 is outside"}},
		{name: "canary selector invalid", env: node, args: []string{"--canary-selector=app in"}, wantErr: []string{"canary selector"}},
		{name: "canary selector empty", env: node, args: []string{"--canary-selector= "}, wantErr: []string{"canary selector"}},
		{name: "state dir relative", env: node, args: []string{"--state-dir=state"}, wantErr: []string{"state directory"}},
		{name: "token file relative", env: node, args: []string{"--peers-token-file=token"}, wantErr: []string{"peers token file"}},
		{
			name: "facts flags",
			env:  map[string]string{"NODE_NAME": "worker-1", "KUBEPULSE_FACTS_READ_STATIC_PODS": "false"},
			args: []string{"--facts-read-static-pods=true", "--facts-read-kubelet-config=false", "--host-root=/"},
			want: with(func(a *Agent) { a.FactsReadKubeletConfig, a.HostRoot = false, "/" }),
		},
		{
			name:    "unparsable boolean",
			env:     map[string]string{"NODE_NAME": "worker-1", "KUBEPULSE_FACTS_READ_STATIC_PODS": "maybe"},
			wantErr: []string{`KUBEPULSE_FACTS_READ_STATIC_PODS="maybe" is not a boolean`},
		},
		{name: "host root relative", env: node, args: []string{"--host-root=host"}, wantErr: []string{"clean absolute path"}},
		{name: "host root unclean", env: node, args: []string{"--host-root=/host/"}, wantErr: []string{"clean absolute path"}},
		{name: "facts interval zero", env: node, args: []string{"--facts-interval-minutes=0"}, wantErr: []string{"facts interval 0m"}},
		{name: "facts interval too long", env: node, args: []string{"--facts-interval-minutes=1441"}, wantErr: []string{"outside 1-1440m"}},
		{
			name: "flags override environment",
			env:  map[string]string{"NODE_NAME": "from-env", "KUBEPULSE_HEARTBEAT_SECONDS": "5"},
			args: []string{"--node-name=from-flag", "--heartbeat-seconds", "20", "--log-level=warn"},
			want: with(func(a *Agent) { a.NodeName, a.HeartbeatSeconds, a.LogLevel = "from-flag", 20, slog.LevelWarn }),
		},
		{
			name: "a flag overrides an unparsable environment value",
			env:  map[string]string{"NODE_NAME": "worker-1", "KUBEPULSE_HEARTBEAT_SECONDS": "ten"},
			args: []string{"--heartbeat-seconds=15"},
			want: with(func(a *Agent) { a.HeartbeatSeconds = 15 }),
		},
		{
			name:    "unparsable environment value",
			env:     map[string]string{"NODE_NAME": "worker-1", "KUBEPULSE_REPORT_SECONDS": "1m"},
			wantErr: []string{`KUBEPULSE_REPORT_SECONDS="1m" is not an integer`},
		},
		{name: "host IP from the downward API", env: map[string]string{"NODE_NAME": "worker-1", "HOST_IP": "172.18.0.2"}, noHostIP: true,
			want: with(func(a *Agent) { a.HostIP = netip.MustParseAddr("172.18.0.2") })},
		{name: "host IP missing with the canary on", env: node, noHostIP: true, wantErr: []string{"HOST_IP", "peers token file"}},
		{name: "host IP not needed with a token file", noHostIP: true,
			env:  map[string]string{"NODE_NAME": "worker-1", "KUBEPULSE_PEERS_TOKEN_FILE": "/etc/kubepulse/peers/token"},
			want: with(func(a *Agent) { a.PeersTokenFile = "/etc/kubepulse/peers/token" })},
		{name: "host IP not needed with the canary off", noHostIP: true,
			env:  map[string]string{"NODE_NAME": "worker-1", "KUBEPULSE_CANARY_ENABLED": "false"},
			want: with(func(a *Agent) { a.CanaryEnabled = false })},
		{name: "host IP not an address", env: map[string]string{"NODE_NAME": "worker-1", "HOST_IP": "node-1"}, noHostIP: true, wantErr: []string{"not an IP literal"}},
		{name: "host IP unspecified", env: map[string]string{"NODE_NAME": "worker-1", "HOST_IP": "0.0.0.0"}, noHostIP: true, wantErr: []string{"unicast"}},
		{name: "node name missing", wantErr: []string{"node name is required", "NODE_NAME"}},
		{name: "node name uppercase", env: map[string]string{"NODE_NAME": "Worker-1"}, wantErr: []string{"DNS-1123 subdomain"}},
		{name: "node name with underscore", env: map[string]string{"NODE_NAME": "worker_1"}, wantErr: []string{"DNS-1123 subdomain"}},
		{
			name: "longest node name whose Lease name fits",
			env:  map[string]string{"NODE_NAME": strings.Repeat("a", maxNodeNameLen)},
			want: with(func(a *Agent) { a.NodeName = strings.Repeat("a", maxNodeNameLen) }),
		},
		{
			name:    "node name too long for its Lease name",
			env:     map[string]string{"NODE_NAME": strings.Repeat("a", maxNodeNameLen+1)},
			wantErr: []string{"at most 237 characters"},
		},
		{name: "namespace invalid", env: node, args: []string{"--pod-namespace=kube.pulse"}, wantErr: []string{"DNS-1123 label"}},
		{name: "namespace empty", env: node, args: []string{"--pod-namespace="}, wantErr: []string{"pod namespace"}},
		{name: "heartbeat zero", env: node, args: []string{"--heartbeat-seconds=0"}, wantErr: []string{"heartbeat interval 0s"}},
		{name: "heartbeat too long", env: node, args: []string{"--heartbeat-seconds=301", "--report-seconds=600"}, wantErr: []string{"heartbeat interval 301s"}},
		{name: "report too short", env: node, args: []string{"--report-seconds=5"}, wantErr: []string{"report interval 5s is outside"}},
		{name: "report too long", env: node, args: []string{"--report-seconds=3601"}, wantErr: []string{"report interval 3601s is outside"}},
		{
			name:    "report shorter than heartbeat",
			env:     node,
			args:    []string{"--heartbeat-seconds=30", "--report-seconds=20"},
			wantErr: []string{"shorter than the heartbeat interval"},
		},
		{name: "metrics on all interfaces", env: node, args: []string{"--metrics-addr=:9469"}, want: with(func(a *Agent) { a.MetricsAddr = ":9469" })},
		{name: "metrics on localhost", env: node, args: []string{"--metrics-addr=localhost:9469"}, want: with(func(a *Agent) { a.MetricsAddr = "localhost:9469" })},
		{name: "metrics address without port", env: node, args: []string{"--metrics-addr=127.0.0.1"}, wantErr: []string{"metrics address"}},
		{name: "metrics port zero", env: node, args: []string{"--metrics-addr=127.0.0.1:0"}, wantErr: []string{"outside 1-65535"}},
		{name: "metrics port too high", env: node, args: []string{"--metrics-addr=127.0.0.1:70000"}, wantErr: []string{"outside 1-65535"}},
		{name: "metrics port named", env: node, args: []string{"--metrics-addr=127.0.0.1:http"}, wantErr: []string{"not a number"}},
		{name: "metrics host name", env: node, args: []string{"--metrics-addr=agent.example:9469"}, wantErr: []string{"IP literal"}},
		{name: "log level unknown", env: node, args: []string{"--log-level=verbose"}, wantErr: []string{`log level "verbose"`}},
		{name: "unknown flag", env: node, args: []string{"--nope"}, wantErr: []string{"flag provided but not defined"}},
		{name: "positional argument", env: node, args: []string{"extra"}, wantErr: []string{"unexpected arguments"}},
		{
			name:    "every invalid setting is reported",
			args:    []string{"--heartbeat-seconds=0", "--metrics-addr=nope", "--log-level=loud"},
			wantErr: []string{"node name is required", "heartbeat interval 0s", "metrics address", "log level"},
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			env := maps.Clone(tc.env)
			if env == nil {
				env = map[string]string{}
			}
			if _, ok := env["HOST_IP"]; !ok && !tc.noHostIP {
				env["HOST_IP"] = "10.0.0.5"
			}
			got, err := LoadAgent(Source{Args: tc.args, Getenv: fakeEnv(env)})
			if len(tc.wantErr) > 0 {
				if err == nil {
					t.Fatalf("LoadAgent succeeded with %+v, want an error", got)
				}
				for _, want := range tc.wantErr {
					if !strings.Contains(err.Error(), want) {
						t.Errorf("error %q does not contain %q", err, want)
					}
				}
				return
			}
			if err != nil {
				t.Fatalf("LoadAgent: %v", err)
			}
			if !tc.noHostIP {
				got.HostIP = netip.Addr{} // injected above; the cases that care set noHostIP
			}
			if !reflect.DeepEqual(got, tc.want) {
				t.Fatalf("LoadAgent:\n got %+v\nwant %+v", got, tc.want)
			}
		})
	}
}

func TestLoadAgentHelp(t *testing.T) {
	var out bytes.Buffer
	_, err := LoadAgent(Source{Args: []string{"-h"}, Output: &out})
	if !errors.Is(err, flag.ErrHelp) {
		t.Fatalf("err = %v, want flag.ErrHelp", err)
	}
	for _, want := range []string{"-node-name", "[env NODE_NAME]", "-heartbeat-seconds", "[env KUBEPULSE_HEARTBEAT_SECONDS]"} {
		if !strings.Contains(out.String(), want) {
			t.Errorf("usage does not mention %q:\n%s", want, out.String())
		}
	}
}

func TestAgentDerivedValues(t *testing.T) {
	a := Agent{NodeName: "worker-1", HeartbeatSeconds: 10, ReportSeconds: 60}
	if got, want := a.LeaseName(), "kubepulse-agent-worker-1"; got != want {
		t.Errorf("LeaseName = %q, want %q", got, want)
	}
	if got := a.HeartbeatInterval().Seconds(); got != 10 {
		t.Errorf("HeartbeatInterval = %vs, want 10s", got)
	}
	if got := a.ReportInterval().Seconds(); got != 60 {
		t.Errorf("ReportInterval = %vs, want 60s", got)
	}
	a.FactsIntervalMinutes = 10
	if got := a.FactsInterval().Minutes(); got != 10 {
		t.Errorf("FactsInterval = %vm, want 10m", got)
	}
	p := Probes{IntervalSeconds: 15, TimeoutMs: 2000}
	if p.Interval() != 15*time.Second || p.Timeout() != 2*time.Second {
		t.Errorf("Probes interval %v timeout %v, want 15s and 2s", p.Interval(), p.Timeout())
	}
	p = Probes{IntervalSeconds: 1, TimeoutMs: 5000}
	if p.Timeout() != time.Second {
		t.Errorf("a timeout longer than the interval = %v, want it capped at 1s", p.Timeout())
	}
}

func TestIsLoopbackAddr(t *testing.T) {
	tests := map[string]bool{
		"127.0.0.1:9469": true,
		"[::1]:9469":     true,
		"localhost:9469": true,
		":9469":          false,
		"0.0.0.0:9469":   false,
		"10.0.0.5:9469":  false,
		"not-an-address": false,
	}
	for addr, want := range tests {
		if got := IsLoopbackAddr(addr); got != want {
			t.Errorf("IsLoopbackAddr(%q) = %v, want %v", addr, got, want)
		}
	}
}
