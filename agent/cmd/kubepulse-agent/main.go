// Command kubepulse-agent is the KubePulse node agent (docs/specs/agent-protocol.md). It runs
// as a hostNetwork DaemonSet and reports over the control channel (Lease, NodeReport and
// NodeFacts) and the data channel (/metrics, scraped by the otelcol sidecar).
//
// This Phase 0 skeleton loads and validates its configuration, serves /healthz, /readyz and
// /metrics on the metrics address, and shuts down gracefully on SIGTERM or SIGINT. The
// sub-systems arrive in Phase 2 (docs/roadmap.md).
package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"syscall"

	"kubepulse.example.io/agent/internal/config"
	"kubepulse.example.io/agent/internal/health"
	"kubepulse.example.io/agent/internal/httpserv"
	"kubepulse.example.io/agent/internal/metrics"
	"kubepulse.example.io/agent/internal/version"
)

// Exit codes.
const (
	exitOK      = 0
	exitFailure = 1
	exitUsage   = 2
)

// pendingSubsystems are the Phase 2 sub-systems, in start-up order (agent-protocol.md,
// "Lifecycle and budgets": heartbeat, then facts, then probes, then log mining).
var pendingSubsystems = []string{"heartbeat", "facts", "probes", "peers", "logtpl", "window", "report"}

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	// After the first signal, restore default handling so that a second one exits at once.
	context.AfterFunc(ctx, stop)
	os.Exit(run(ctx, os.Args[1:], os.Getenv, os.Stderr))
}

// run loads the configuration, binds the metrics address and serves until ctx is done. It
// returns the process exit code.
func run(ctx context.Context, args []string, getenv func(string) string, stderr io.Writer) int {
	cfg, err := config.LoadAgent(config.Source{Args: args, Getenv: getenv, Output: stderr})
	if errors.Is(err, flag.ErrHelp) {
		return exitOK
	}
	if err != nil {
		_, _ = fmt.Fprintf(stderr, "kubepulse-agent: invalid configuration:\n%v\n", err)
		return exitUsage
	}
	logger := slog.New(slog.NewJSONHandler(stderr, &slog.HandlerOptions{Level: cfg.LogLevel}))
	logger.Info("starting kubepulse-agent", "version", version.Version, "commit", version.Commit, "config", cfg)
	if !config.IsLoopbackAddr(cfg.MetricsAddr) {
		logger.Warn("metrics address is not loopback; on hostNetwork it is reachable from the node network",
			"addr", cfg.MetricsAddr)
	}

	ln, err := (&net.ListenConfig{}).Listen(ctx, "tcp", cfg.MetricsAddr)
	if err != nil {
		logger.Error("cannot listen on the metrics address", "addr", cfg.MetricsAddr, "err", err)
		return exitFailure
	}
	if err := serve(ctx, ln, logger); err != nil {
		logger.Error("kubepulse-agent stopped with an error", "err", err)
		return exitFailure
	}
	logger.Info("kubepulse-agent stopped")
	return exitOK
}

// serve starts the sub-systems and serves the agent's endpoints on ln until ctx is done.
func serve(ctx context.Context, ln net.Listener, logger *slog.Logger) error {
	var ready health.Readiness
	srv := httpserv.New(newHandler(&ready, logger), logger)

	// TODO(phase-2): start the sub-systems in pendingSubsystems order, each in its own
	// goroutine so a failing one never blocks the heartbeat, and stop them when ctx is done.
	logger.Info("sub-systems are not enabled in this build (Phase 2)", "pending", pendingSubsystems)

	ready.Set(true)
	context.AfterFunc(ctx, func() { ready.Set(false) })
	logger.Info("serving /healthz, /readyz and /metrics", "addr", ln.Addr().String())
	return httpserv.Serve(ctx, srv, ln, httpserv.ShutdownTimeout)
}

// newHandler returns the agent's routes. No route reads a request body.
func newHandler(ready *health.Readiness, logger *slog.Logger) http.Handler {
	mux := http.NewServeMux()
	mux.Handle("GET /healthz", health.Live())
	mux.Handle("GET /readyz", ready.Handler())
	mux.Handle("GET /metrics", metrics.Handler(gather, logger))
	return mux
}

// gather returns the agent's metric families. Phase 2 sub-systems add theirs here.
func gather() []metrics.Family {
	return []metrics.Family{
		metrics.BuildInfo(metrics.AgentBuildInfo, version.Version, version.Commit),
	}
}
