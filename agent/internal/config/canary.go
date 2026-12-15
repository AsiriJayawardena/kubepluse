package config

import (
	"errors"
	"fmt"
	"log/slog"
	"net/netip"
	"strings"
)

// Canary defaults (docs/specs/config.md: canary.port, agent.probes.largePayload.bytes,
// agent.probes.dns.names).
const (
	DefaultCanaryPort        = 8080
	DefaultLargePayloadBytes = 65536
	DefaultDNSNames          = "kubernetes.default.svc.cluster.local"
)

// Bounds on canary settings. The large payload is held in memory for the life of the process,
// and the canary's memory limit is small (16Mi by default), so it is capped at 1 MiB. The DNS
// name bounds equal values.schema.json's.
const (
	MaxLargePayloadBytes = 1 << 20
	MinPeersTokenBytes   = 16
	MaxDNSNames          = 32
	maxDNSNameLen        = 253
)

// Canary is the validated configuration of kubepulse-canary.
type Canary struct {
	// Port is the listen port for /ok, /large, /healthz, /metrics and PUT /peers.
	Port int
	// LargePayloadBytes is the size of the GET /large response.
	LargePayloadBytes int
	// HostIP is the node's IP (downward API status.hostIP). Without a token, PUT /peers is
	// accepted only from this address. The zero value means unset.
	HostIP netip.Addr
	// PeersTokenFile is the path of the mounted canary.peersTokenSecret, if any.
	PeersTokenFile string
	// PeersToken is the content of PeersTokenFile without surrounding whitespace. When set,
	// PUT /peers requires it as a bearer token instead of checking the source address.
	PeersToken Secret
	// NodeName labels the canary's probe metrics (downward API spec.nodeName). Optional: the
	// local agent re-exports the results with its own node name.
	NodeName string
	// Probes are the cross-node probe settings (agent.probes.crossNode).
	Probes Probes
	// DNSEnabled turns the DNS probe on (agent.probes.dns.enabled).
	DNSEnabled bool
	// DNSNames are the names resolved every interval (agent.probes.dns.names).
	DNSNames []string
	// LargePayloadEnabled turns the large-payload probe on (agent.probes.largePayload.enabled).
	LargePayloadEnabled bool
	// LogLevel is the minimum level logged.
	LogLevel slog.Level
}

// LoadCanary reads the canary's configuration from src, reads the peers token file if one is
// configured, and validates the result. It returns flag.ErrHelp when the arguments ask for help.
func LoadCanary(src Source) (Canary, error) {
	l := newLoader("kubepulse-canary", src)
	var c Canary
	var hostIP, dnsNames, level string
	l.intVar(&c.Port, "port", "KUBEPULSE_CANARY_PORT", DefaultCanaryPort,
		"listen port for /ok, /large, /healthz, /metrics and PUT /peers")
	l.intVar(&c.LargePayloadBytes, "large-payload-bytes", "KUBEPULSE_LARGE_PAYLOAD_BYTES", DefaultLargePayloadBytes,
		"size in bytes of the GET /large response")
	l.stringVar(&hostIP, "host-ip", "HOST_IP", "",
		"this node's IP, from the downward API (status.hostIP); PUT /peers is accepted only from it unless a token is set")
	l.stringVar(&c.PeersTokenFile, "peers-token-file", "KUBEPULSE_PEERS_TOKEN_FILE", "",
		"file holding the bearer token required by PUT /peers instead of the source-address check")
	l.stringVar(&c.NodeName, "node-name", "NODE_NAME", "",
		"name of this node, from the downward API (spec.nodeName); labels the probe metrics")
	l.probeVars(&c.Probes)
	l.boolVar(&c.DNSEnabled, "probe-dns-enabled", "KUBEPULSE_PROBE_DNS_ENABLED", true,
		"resolve the DNS names every probe interval")
	l.stringVar(&dnsNames, "probe-dns-names", "KUBEPULSE_PROBE_DNS_NAMES", DefaultDNSNames,
		"comma-separated names to resolve; end a name with '.' to skip the search domains")
	l.boolVar(&c.LargePayloadEnabled, "probe-large-payload-enabled", "KUBEPULSE_PROBE_LARGE_PAYLOAD_ENABLED", true,
		"fetch GET /large from one random peer every probe interval")
	l.stringVar(&level, "log-level", "KUBEPULSE_LOG_LEVEL", "info", "debug, info, warn or error")
	if err := l.parse(src.Args); err != nil {
		return Canary{}, err
	}

	var errs []error
	lvl, err := parseLogLevel(level)
	errs = append(errs, err)
	c.LogLevel = lvl
	c.DNSNames = splitList(dnsNames)
	if hostIP != "" {
		addr, err := netip.ParseAddr(hostIP)
		if err != nil {
			errs = append(errs, fmt.Errorf("host IP %q is not an IP literal", hostIP))
		} else {
			c.HostIP = addr.Unmap()
		}
	}
	if c.PeersTokenFile != "" {
		token, err := readToken(src, c.PeersTokenFile)
		errs = append(errs, err)
		c.PeersToken = token
	}
	if err := errors.Join(errs...); err != nil {
		return Canary{}, err
	}
	if err := c.Validate(); err != nil {
		return Canary{}, err
	}
	return c, nil
}

func readToken(src Source, path string) (Secret, error) {
	if src.ReadFile == nil {
		return "", errors.New("peers token file is set but no file reader is configured")
	}
	b, err := src.ReadFile(path)
	if err != nil {
		return "", fmt.Errorf("read peers token file: %w", err)
	}
	return Secret(strings.TrimSpace(string(b))), nil
}

// maxPeersTokenFileBytes caps a token file read by the agent.
const maxPeersTokenFileBytes = 4096

// ReadPeersToken reads the peers token file at path with readFile and validates it with the
// canary's rules (at least 16 visible ASCII characters, surrounding whitespace trimmed). The
// agent calls it before every PUT /peers, so a rotated Secret is picked up. Errors never contain
// the token.
func ReadPeersToken(readFile func(string) ([]byte, error), path string) (Secret, error) {
	b, err := readFile(path)
	if err != nil {
		return "", fmt.Errorf("read peers token file: %w", err)
	}
	if len(b) > maxPeersTokenFileBytes {
		return "", fmt.Errorf("peers token file is larger than %d bytes", maxPeersTokenFileBytes)
	}
	token := strings.TrimSpace(string(b))
	if err := validateToken(token); err != nil {
		return "", err
	}
	return Secret(token), nil
}

// Validate reports every invalid setting. Error messages never contain the token.
func (c Canary) Validate() error {
	var errs []error
	if err := validatePort(c.Port); err != nil {
		errs = append(errs, err)
	}
	if c.LargePayloadBytes < 1 || c.LargePayloadBytes > MaxLargePayloadBytes {
		errs = append(errs, fmt.Errorf("large payload of %d bytes is outside 1-%d", c.LargePayloadBytes, MaxLargePayloadBytes))
	}
	if c.HostIP.IsValid() {
		if c.HostIP.Zone() != "" || c.HostIP.IsUnspecified() || c.HostIP.IsMulticast() {
			errs = append(errs, fmt.Errorf("host IP %s is not a unicast address without a zone", c.HostIP))
		}
	}
	if c.PeersTokenFile != "" || c.PeersToken != "" {
		if err := validateToken(c.PeersToken.Value()); err != nil {
			errs = append(errs, err)
		}
	}
	if !c.HostIP.IsValid() && c.PeersToken == "" {
		errs = append(errs, errors.New(
			"PUT /peers needs HOST_IP (downward API status.hostIP) or a peers token file; neither is set"))
	}
	if c.NodeName != "" {
		if err := validateDNSSubdomain(c.NodeName, 253); err != nil {
			errs = append(errs, fmt.Errorf("node name %q: %w", c.NodeName, err))
		}
	}
	errs = append(errs, c.Probes.validate()...)
	if len(c.DNSNames) > MaxDNSNames {
		errs = append(errs, fmt.Errorf("%d DNS names exceed the limit of %d", len(c.DNSNames), MaxDNSNames))
	}
	for _, n := range c.DNSNames {
		if len(n) > maxDNSNameLen {
			errs = append(errs, fmt.Errorf("DNS name of %d characters exceeds %d", len(n), maxDNSNameLen))
		}
	}
	if c.DNSEnabled && len(c.DNSNames) == 0 {
		errs = append(errs, errors.New("the DNS probe is enabled but no DNS names are set"))
	}
	return errors.Join(errs...)
}

// splitList splits a comma-separated list, trimming spaces and dropping empty items.
func splitList(s string) []string {
	var out []string
	for _, item := range strings.Split(s, ",") {
		if item = strings.TrimSpace(item); item != "" {
			out = append(out, item)
		}
	}
	return out
}

// validateToken requires at least MinPeersTokenBytes of visible ASCII, so the token is usable in
// an Authorization header.
func validateToken(token string) error {
	if len(token) < MinPeersTokenBytes {
		return fmt.Errorf("peers token is shorter than %d bytes", MinPeersTokenBytes)
	}
	for i := 0; i < len(token); i++ {
		if token[i] < 0x21 || token[i] > 0x7e {
			return errors.New("peers token must be visible ASCII without spaces")
		}
	}
	return nil
}

// PeersAuth names how PUT /peers is authorized: "token" or "host-ip".
func (c Canary) PeersAuth() string {
	if c.PeersToken != "" {
		return "token"
	}
	return "host-ip"
}

// LogValue implements slog.LogValuer. It omits the token.
func (c Canary) LogValue() slog.Value {
	hostIP := ""
	if c.HostIP.IsValid() {
		hostIP = c.HostIP.String()
	}
	return slog.GroupValue(
		slog.Int("port", c.Port),
		slog.Int("largePayloadBytes", c.LargePayloadBytes),
		slog.String("hostIP", hostIP),
		slog.String("peersAuth", c.PeersAuth()),
		slog.String("peersTokenFile", c.PeersTokenFile),
		slog.String("node", c.NodeName),
		slog.Bool("probeCrossNodeEnabled", c.Probes.CrossNodeEnabled),
		slog.Int("probeIntervalSeconds", c.Probes.IntervalSeconds),
		slog.Int("probeTimeoutMs", c.Probes.TimeoutMs),
		slog.Bool("probeDNSEnabled", c.DNSEnabled),
		slog.Any("probeDNSNames", c.DNSNames),
		slog.Bool("probeLargePayloadEnabled", c.LargePayloadEnabled),
		slog.String("logLevel", c.LogLevel.String()),
	)
}
