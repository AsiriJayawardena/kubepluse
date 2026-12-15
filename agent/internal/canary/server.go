// Package canary implements the HTTP API of kubepulse-canary (docs/specs/agent-protocol.md,
// "Canary"): GET /ok, GET /large, GET /healthz, GET /metrics and PUT /peers.
//
// The canary has no API-server access. The local agent pushes the list of remote canary pod
// IPs with PUT /peers, which is accepted only from the node's host IP or, when a peers token is
// configured, only with that bearer token.
//
// Prober (prober.go) probes the peers every agent.probes.crossNode.intervalSeconds: GET /ok on
// every peer, a lookup of agent.probes.dns.names and GET /large from one random peer, exported
// as kubepulse_probe_success_ratio{source="canary"} and kubepulse_probe_latency_seconds. Before
// the first accepted PUT /peers it probes no peers.
//
// TODO(phase-2): with canary.headlessService set, use the headless Service for peers until the
// first PUT /peers (agent-protocol.md, "Canary"). Not built yet; the default is off.
package canary

import (
	"crypto/sha256"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"mime"
	"net/http"
	"net/netip"
	"slices"
	"strconv"
	"strings"
	"sync/atomic"

	"kubepulse.example.io/agent/internal/health"
	"kubepulse.example.io/agent/internal/metrics"
)

// Limits on PUT /peers (agent-protocol.md: IP literals only, at most 5,000).
const (
	MaxPeers = 5000
	// MaxBodyBytes caps every request body. 5,000 IPv6 literals in compact JSON take about
	// 240 KiB, so this leaves room for formatting.
	MaxBodyBytes = 512 << 10
)

const (
	okBody          = "ok"
	payloadAlphabet = "abcdefghijklmnopqrstuvwxyz"
)

// Options configures a Server.
type Options struct {
	// LargePayloadBytes is the size of the GET /large response.
	LargePayloadBytes int
	// HostIP is the node's IP. Without PeersToken, PUT /peers is accepted only from it.
	HostIP netip.Addr
	// PeersToken, when set, is the bearer token PUT /peers requires instead of the source check.
	PeersToken string
	// Version and Commit label kubepulse_canary_build_info.
	Version, Commit string
	// Metrics, when set, adds families to /metrics (the prober's).
	Metrics func() []metrics.Family
	// Logger receives request rejections and peer-list changes; nil uses slog.Default().
	Logger *slog.Logger
}

// result is the outcome of a PUT /peers request, exported as the "result" label.
type result int

const (
	resultAccepted result = iota
	resultUnauthorized
	resultForbidden
	resultInvalid
	numResults
)

var resultNames = [numResults]string{"accepted", "unauthorized", "forbidden", "invalid"}

// Server serves the canary API. Create it with New.
type Server struct {
	large     []byte
	hostIP    netip.Addr
	tokenHash []byte // sha256 of the peers token; nil in host-IP mode
	version   string
	commit    string
	extra     func() []metrics.Family
	logger    *slog.Logger

	peers   atomic.Pointer[[]netip.Addr] // nil until the first accepted PUT /peers
	updates [numResults]atomic.Uint64
}

// New validates opts and returns a Server.
func New(opts Options) (*Server, error) {
	if opts.LargePayloadBytes < 1 {
		return nil, fmt.Errorf("large payload of %d bytes: must be positive", opts.LargePayloadBytes)
	}
	if !opts.HostIP.IsValid() && opts.PeersToken == "" {
		return nil, errors.New("PUT /peers needs a host IP or a peers token")
	}
	s := &Server{
		large:   make([]byte, opts.LargePayloadBytes),
		hostIP:  opts.HostIP.Unmap().WithZone(""),
		version: opts.Version,
		commit:  opts.Commit,
		extra:   opts.Metrics,
		logger:  opts.Logger,
	}
	if s.logger == nil {
		s.logger = slog.Default()
	}
	for i := range s.large {
		s.large[i] = payloadAlphabet[i%len(payloadAlphabet)]
	}
	if opts.PeersToken != "" {
		sum := sha256.Sum256([]byte(opts.PeersToken))
		s.tokenHash = sum[:]
	}
	return s, nil
}

// Handler returns the canary's routes. Every request body is capped at MaxBodyBytes.
func (s *Server) Handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /ok", s.handleOK)
	mux.HandleFunc("GET /large", s.handleLarge)
	mux.Handle("GET /healthz", health.Live())
	mux.Handle("GET /metrics", metrics.Handler(s.gather, s.logger))
	mux.HandleFunc("PUT /peers", s.handlePeers)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		r.Body = http.MaxBytesReader(w, r.Body, MaxBodyBytes)
		mux.ServeHTTP(w, r)
	})
}

// Peers returns a copy of the peer list from the most recent accepted PUT /peers, sorted and
// without duplicates, and whether any PUT /peers has been accepted yet.
func (s *Server) Peers() ([]netip.Addr, bool) {
	p := s.peers.Load()
	if p == nil {
		return nil, false
	}
	return slices.Clone(*p), true
}

func (s *Server) handleOK(w http.ResponseWriter, _ *http.Request) {
	h := w.Header()
	h.Set("Content-Type", "text/plain; charset=utf-8")
	h.Set("Content-Length", strconv.Itoa(len(okBody)))
	h.Set("Cache-Control", "no-store")
	_, _ = io.WriteString(w, okBody)
}

func (s *Server) handleLarge(w http.ResponseWriter, _ *http.Request) {
	h := w.Header()
	h.Set("Content-Type", "application/octet-stream")
	h.Set("Content-Length", strconv.Itoa(len(s.large)))
	h.Set("Cache-Control", "no-store")
	_, _ = w.Write(s.large)
}

// peersRequest is the PUT /peers body: {"peers": ["10.244.1.5", ...]}.
type peersRequest struct {
	Peers []string `json:"peers"`
}

func (s *Server) handlePeers(w http.ResponseWriter, r *http.Request) {
	if res, code, msg := s.authorize(r); res != resultAccepted {
		s.reject(w, r, res, code, msg)
		return
	}
	if mt, _, err := mime.ParseMediaType(r.Header.Get("Content-Type")); err != nil || mt != "application/json" {
		s.reject(w, r, resultInvalid, http.StatusUnsupportedMediaType, "content type must be application/json")
		return
	}
	if r.ContentLength > MaxBodyBytes {
		s.reject(w, r, resultInvalid, http.StatusRequestEntityTooLarge, tooLarge)
		return
	}
	peers, code, err := decodePeers(r.Body)
	if err != nil {
		s.reject(w, r, resultInvalid, code, err.Error())
		return
	}
	s.peers.Store(&peers)
	s.updates[resultAccepted].Add(1)
	s.logger.Debug("peer list replaced", "peers", len(peers))
	w.WriteHeader(http.StatusNoContent)
}

// authorize applies the source rule of agent-protocol.md. With a token, the bearer token is
// required and the source address is not checked. Without one, the TCP peer address must be the
// host IP. Forwarding headers such as X-Forwarded-For are never consulted.
func (s *Server) authorize(r *http.Request) (res result, code int, msg string) {
	if s.tokenHash != nil {
		token, ok := bearerToken(r.Header.Get("Authorization"))
		sum := sha256.Sum256([]byte(token))
		if !ok || subtle.ConstantTimeCompare(sum[:], s.tokenHash) != 1 {
			return resultUnauthorized, http.StatusUnauthorized, "a valid bearer token is required"
		}
		return resultAccepted, 0, ""
	}
	src, err := netip.ParseAddrPort(r.RemoteAddr)
	if err != nil || src.Addr().Unmap().WithZone("") != s.hostIP {
		return resultForbidden, http.StatusForbidden, "PUT /peers is accepted only from this node's host IP"
	}
	return resultAccepted, 0, ""
}

// bearerToken extracts the token from an Authorization header of the form "Bearer <token>".
// The scheme is case-insensitive (RFC 9110, section 11.1).
func bearerToken(header string) (string, bool) {
	scheme, token, ok := strings.Cut(header, " ")
	if !ok || !strings.EqualFold(scheme, "Bearer") {
		return "", false
	}
	token = strings.TrimLeft(token, " ")
	return token, token != ""
}

const tooLarge = "request body is too large"

// decodePeers parses and validates a PUT /peers body. On failure it returns the HTTP status
// and an error whose message never echoes the request content.
func decodePeers(body io.Reader) ([]netip.Addr, int, error) {
	dec := json.NewDecoder(body)
	dec.DisallowUnknownFields()
	var req peersRequest
	err := dec.Decode(&req)
	if err == nil {
		if _, tokErr := dec.Token(); !errors.Is(tokErr, io.EOF) {
			err = tokErr
			if err == nil {
				err = errors.New("trailing data")
			}
		}
	}
	if err != nil {
		var maxErr *http.MaxBytesError
		if errors.As(err, &maxErr) {
			return nil, http.StatusRequestEntityTooLarge, errors.New(tooLarge)
		}
		return nil, http.StatusBadRequest, errors.New(`body must be one JSON object {"peers": ["<ip>", ...]}`)
	}
	if req.Peers == nil {
		return nil, http.StatusBadRequest, errors.New(`"peers" is required; send [] for no peers`)
	}
	if len(req.Peers) > MaxPeers {
		return nil, http.StatusBadRequest, fmt.Errorf("%d peers exceed the limit of %d", len(req.Peers), MaxPeers)
	}
	peers := make([]netip.Addr, 0, len(req.Peers))
	for i, p := range req.Peers {
		addr, err := netip.ParseAddr(p)
		if err != nil || addr.Zone() != "" {
			return nil, http.StatusBadRequest, fmt.Errorf("peers[%d] is not an IP literal", i)
		}
		addr = addr.Unmap()
		if addr.IsUnspecified() || addr.IsLoopback() || addr.IsMulticast() {
			return nil, http.StatusBadRequest, fmt.Errorf("peers[%d] is not a unicast pod address", i)
		}
		peers = append(peers, addr)
	}
	slices.SortFunc(peers, func(a, b netip.Addr) int { return a.Compare(b) })
	return slices.Compact(peers), 0, nil
}

func (s *Server) reject(w http.ResponseWriter, r *http.Request, res result, code int, msg string) {
	s.updates[res].Add(1)
	// Authorization failures can come from any pod, so they are logged at debug level only and
	// counted in kubepulse_canary_peer_updates_total. An invalid body from an authorized sender
	// points to an agent bug and is logged at warn level.
	level := slog.LevelDebug
	if res == resultInvalid {
		level = slog.LevelWarn
	}
	s.logger.Log(r.Context(), level, "PUT /peers rejected",
		"result", resultNames[res], "status", code, "remote", r.RemoteAddr, "reason", msg)
	if code == http.StatusUnauthorized {
		w.Header().Set("WWW-Authenticate", `Bearer realm="kubepulse-canary"`)
	}
	http.Error(w, msg, code)
}

func (s *Server) gather() []metrics.Family {
	n := 0
	if p := s.peers.Load(); p != nil {
		n = len(*p)
	}
	peers := metrics.CanaryPeers.Family()
	peers.Samples = []metrics.Sample{metrics.CanaryPeers.Sample(float64(n))}

	updates := metrics.CanaryPeerUpdatesTotal.Family()
	for res := range numResults {
		updates.Samples = append(updates.Samples,
			metrics.CanaryPeerUpdatesTotal.Sample(float64(s.updates[res].Load()), resultNames[res]))
	}
	families := []metrics.Family{
		metrics.BuildInfo(metrics.CanaryBuildInfo, s.version, s.commit),
		peers,
		updates,
	}
	if s.extra != nil {
		families = append(families, s.extra()...)
	}
	return families
}
