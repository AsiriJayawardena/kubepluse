// Package config loads and validates the configuration of the agent and the canary.
//
// Every setting is read from a command-line flag, then from an environment variable, then
// from a default, in that order. The chart sets NODE_NAME, POD_NAMESPACE and HOST_IP through
// the downward API and the other settings from Helm values (docs/specs/config.md).
//
// # Agent (kubepulse-agent)
//
//	flag                 environment                  default          source
//	--node-name          NODE_NAME                    (required)       downward API spec.nodeName
//	--pod-namespace      POD_NAMESPACE                kubepulse-agent  downward API metadata.namespace
//	--heartbeat-seconds  KUBEPULSE_HEARTBEAT_SECONDS  10               agent.heartbeatSeconds
//	--report-seconds     KUBEPULSE_REPORT_SECONDS     60               agent.reportSeconds
//	--metrics-addr       KUBEPULSE_METRICS_ADDR       127.0.0.1:9469   agent-protocol.md, pod layout
//	--host-root          KUBEPULSE_HOST_ROOT          /host            where the chart mounts the read-only hostPaths
//	--facts-interval-minutes  KUBEPULSE_FACTS_INTERVAL_MINUTES  10     agent.facts.intervalMinutes
//	--facts-read-kubelet-config  KUBEPULSE_FACTS_READ_KUBELET_CONFIG  true  agent.facts.readKubeletConfig
//	--facts-read-static-pods  KUBEPULSE_FACTS_READ_STATIC_PODS  true   agent.facts.readStaticPods
//	--state-dir          KUBEPULSE_STATE_DIR          /var/lib/kubepulse  the read-write hostPath
//	--canary-enabled     KUBEPULSE_CANARY_ENABLED     true             canary.enabled
//	--canary-port        KUBEPULSE_CANARY_PORT        8080             canary.port
//	--canary-selector    KUBEPULSE_CANARY_SELECTOR    app.kubernetes.io/name=kubepulse,app.kubernetes.io/component=canary
//	--peers-token-file   KUBEPULSE_PEERS_TOKEN_FILE   (none)           canary.peersTokenSecret, re-read before every PUT /peers
//	--probe-cross-node-enabled  KUBEPULSE_PROBE_CROSS_NODE_ENABLED  true  agent.probes.crossNode.enabled
//	--probe-interval-seconds    KUBEPULSE_PROBE_INTERVAL_SECONDS    15    agent.probes.crossNode.intervalSeconds
//	--probe-timeout-ms          KUBEPULSE_PROBE_TIMEOUT_MS          2000  agent.probes.crossNode.timeoutMs
//	--logtpl-enabled     KUBEPULSE_LOGTPL_ENABLED     false            agent.logTemplates.enabled
//	--logtpl-paths       KUBEPULSE_LOGTPL_PATHS       /var/log/pods    agent.logTemplates.paths (comma-separated host paths under /var/log)
//	--logtpl-max-templates-per-container  KUBEPULSE_LOGTPL_MAX_TEMPLATES_PER_CONTAINER  500  agent.logTemplates.maxTemplatesPerContainer
//	--logtpl-similarity-threshold  KUBEPULSE_LOGTPL_SIMILARITY_THRESHOLD  0.5  agent.logTemplates.similarityThreshold
//	--logtpl-depth       KUBEPULSE_LOGTPL_DEPTH       4                agent.logTemplates.depth
//	--logtpl-redact      KUBEPULSE_LOGTPL_REDACT      all six classes  agent.logTemplates.redact
//	--logtpl-max-lines-per-second  KUBEPULSE_LOGTPL_MAX_LINES_PER_SECOND  1000  agent.logTemplates.maxLinesPerSecond
//	--logtpl-max-open-files  KUBEPULSE_LOGTPL_MAX_OPEN_FILES  256      agent.logTemplates.maxOpenFiles
//	--large-cluster      KUBEPULSE_LARGE_CLUSTER      auto             agent.largeCluster.mode (auto, on, off)
//	--large-cluster-auto-threshold-nodes  KUBEPULSE_LARGE_CLUSTER_AUTO_THRESHOLD_NODES  500  agent.largeCluster.autoThresholdNodes
//	--large-cluster-max-lease-writes-per-second  KUBEPULSE_LARGE_CLUSTER_MAX_LEASE_WRITES_PER_SECOND  100  agent.largeCluster.maxLeaseWritesPerSecond
//	--large-cluster-same-zone-peers  KUBEPULSE_LARGE_CLUSTER_SAME_ZONE_PEERS  16  agent.largeCluster.sameZonePeers
//	--large-cluster-cross-zone-peers  KUBEPULSE_LARGE_CLUSTER_CROSS_ZONE_PEERS  16  agent.largeCluster.crossZonePeers
//	--remote-write-address-file  KUBEPULSE_REMOTE_WRITE_ADDRESS_FILE  (none)  the store-endpoint init container's file (bundled store, collection.storeAddress.mode auto)
//	--remote-write-service  KUBEPULSE_REMOTE_WRITE_SERVICE  (none)     <namespace>/<name> of the store's Service, checked every 10 minutes
//	--log-level          KUBEPULSE_LOG_LEVEL          info
//
// The subcommand `kubepulse-agent resolve-remote-write` (the store-endpoint init container) takes
// flags only; cmd/kubepulse-agent parses them (agent-protocol.md, "Process configuration").
//
// # Canary (kubepulse-canary)
//
//	flag                   environment                    default  source
//	--port                 KUBEPULSE_CANARY_PORT          8080     canary.port
//	--large-payload-bytes  KUBEPULSE_LARGE_PAYLOAD_BYTES  65536    agent.probes.largePayload.bytes
//	--host-ip              HOST_IP                        (none)   downward API status.hostIP
//	--peers-token-file     KUBEPULSE_PEERS_TOKEN_FILE     (none)   canary.peersTokenSecret, mounted as a file
//	--node-name            NODE_NAME                      (none)   downward API spec.nodeName; labels the probe metrics
//	--probe-cross-node-enabled, --probe-interval-seconds, --probe-timeout-ms  as for the agent
//	--probe-dns-enabled    KUBEPULSE_PROBE_DNS_ENABLED    true     agent.probes.dns.enabled
//	--probe-dns-names      KUBEPULSE_PROBE_DNS_NAMES      kubernetes.default.svc.cluster.local  agent.probes.dns.names, comma-separated
//	--probe-large-payload-enabled  KUBEPULSE_PROBE_LARGE_PAYLOAD_ENABLED  true  agent.probes.largePayload.enabled
//	--log-level            KUBEPULSE_LOG_LEVEL            info
//
// The canary accepts PUT /peers from HOST_IP or, when a peers token file is set, from any
// source that presents the token (agent-protocol.md, "Canary"). One of the two is required.
package config

import (
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/netip"
	"regexp"
	"strconv"
	"strings"
)

// Source is where configuration comes from. The binaries pass the process's values; tests
// pass fakes.
type Source struct {
	// Args are the command-line arguments without the program name.
	Args []string
	// Getenv looks up an environment variable; it returns "" when unset.
	Getenv func(string) string
	// ReadFile reads a file. The canary uses it for the peers token file.
	ReadFile func(string) ([]byte, error)
	// Output receives usage text and flag errors; nil discards them.
	Output io.Writer
}

// Secret holds a credential. Its String, GoString and MarshalText methods return a fixed
// placeholder, so formatting or logging a config never prints it.
type Secret string

const redacted = "<redacted>"

// Value returns the credential itself.
func (s Secret) Value() string { return string(s) }

// String implements fmt.Stringer without revealing the credential.
func (s Secret) String() string { return redacted }

// GoString implements fmt.GoStringer without revealing the credential.
func (s Secret) GoString() string { return redacted }

// MarshalText implements encoding.TextMarshaler without revealing the credential.
func (s Secret) MarshalText() ([]byte, error) { return []byte(redacted), nil }

// loader binds flags whose defaults come from environment variables.
type loader struct {
	fs     *flag.FlagSet
	getenv func(string) string
	// envErrs holds environment values that failed to parse, keyed by flag name. They are
	// reported only when the flag itself was not set.
	envErrs map[string]error
}

func newLoader(program string, src Source) *loader {
	out := src.Output
	if out == nil {
		out = io.Discard
	}
	getenv := src.Getenv
	if getenv == nil {
		getenv = func(string) string { return "" }
	}
	fs := flag.NewFlagSet(program, flag.ContinueOnError)
	fs.SetOutput(out)
	fs.Usage = func() {
		_, _ = fmt.Fprintf(fs.Output(), "Usage of %s:\n", program)
		fs.PrintDefaults()
		_, _ = fmt.Fprintln(fs.Output(), "\nEach flag falls back to the environment variable shown, then to its default.")
	}
	return &loader{fs: fs, getenv: getenv, envErrs: map[string]error{}}
}

func (l *loader) stringVar(p *string, name, env, def, usage string) {
	if v := strings.TrimSpace(l.getenv(env)); v != "" {
		def = v
	}
	l.fs.StringVar(p, name, def, fmt.Sprintf("%s [env %s]", usage, env))
}

func (l *loader) intVar(p *int, name, env string, def int, usage string) {
	if v := strings.TrimSpace(l.getenv(env)); v != "" {
		n, err := strconv.Atoi(v)
		if err != nil {
			l.envErrs[name] = fmt.Errorf("%s=%q is not an integer", env, v)
		} else {
			def = n
		}
	}
	l.fs.IntVar(p, name, def, fmt.Sprintf("%s [env %s]", usage, env))
}

func (l *loader) boolVar(p *bool, name, env string, def bool, usage string) {
	if v := strings.TrimSpace(l.getenv(env)); v != "" {
		b, err := strconv.ParseBool(v)
		if err != nil {
			l.envErrs[name] = fmt.Errorf("%s=%q is not a boolean", env, v)
		} else {
			def = b
		}
	}
	l.fs.BoolVar(p, name, def, fmt.Sprintf("%s [env %s]", usage, env))
}

// parse parses args. It returns flag.ErrHelp for -h and -help.
func (l *loader) parse(args []string) error {
	if err := l.fs.Parse(args); err != nil {
		return err
	}
	if l.fs.NArg() > 0 {
		return fmt.Errorf("unexpected arguments %q", l.fs.Args())
	}
	l.fs.Visit(func(f *flag.Flag) { delete(l.envErrs, f.Name) })
	var errs []error
	l.fs.VisitAll(func(f *flag.Flag) {
		if err, ok := l.envErrs[f.Name]; ok {
			errs = append(errs, err)
		}
	})
	return errors.Join(errs...)
}

// ParseLogLevel parses debug, info (or empty), warn (or warning) and error, in any case.
func ParseLogLevel(s string) (slog.Level, error) { return parseLogLevel(s) }

func parseLogLevel(s string) (slog.Level, error) {
	switch strings.ToLower(strings.TrimSpace(s)) {
	case "debug":
		return slog.LevelDebug, nil
	case "info", "":
		return slog.LevelInfo, nil
	case "warn", "warning":
		return slog.LevelWarn, nil
	case "error":
		return slog.LevelError, nil
	default:
		return 0, fmt.Errorf("log level %q: want debug, info, warn or error", s)
	}
}

var (
	dns1123Label     = regexp.MustCompile(`^[a-z0-9]([-a-z0-9]*[a-z0-9])?$`)
	dns1123Subdomain = regexp.MustCompile(`^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$`)
)

func validateDNSLabel(s string) error {
	if len(s) > 63 || !dns1123Label.MatchString(s) {
		return errors.New("must be a DNS-1123 label (lowercase alphanumerics and '-', at most 63 characters)")
	}
	return nil
}

func validateDNSSubdomain(s string, maxLen int) error {
	if len(s) > maxLen || !dns1123Subdomain.MatchString(s) {
		return fmt.Errorf("must be a DNS-1123 subdomain of at most %d characters", maxLen)
	}
	return nil
}

func validatePort(n int) error {
	if n < 1 || n > 65535 {
		return fmt.Errorf("port %d is outside 1-65535", n)
	}
	return nil
}

// validateListenAddr accepts host:port where host is empty, "localhost" or an IP literal.
func validateListenAddr(addr string) error {
	host, port, err := net.SplitHostPort(addr)
	if err != nil {
		return err
	}
	n, err := strconv.Atoi(port)
	if err != nil {
		return fmt.Errorf("port %q is not a number", port)
	}
	if err := validatePort(n); err != nil {
		return err
	}
	if host == "" || host == "localhost" {
		return nil
	}
	ip, err := netip.ParseAddr(host)
	if err != nil || ip.Zone() != "" {
		return fmt.Errorf("host %q must be empty, localhost or an IP literal without a zone", host)
	}
	return nil
}

// IsLoopbackAddr reports whether a valid listen address binds only to the loopback interface.
func IsLoopbackAddr(addr string) bool {
	host, _, err := net.SplitHostPort(addr)
	if err != nil {
		return false
	}
	if host == "localhost" {
		return true
	}
	ip, err := netip.ParseAddr(host)
	return err == nil && ip.IsLoopback()
}
