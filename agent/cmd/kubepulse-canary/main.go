// Command kubepulse-canary is the KubePulse canary (docs/specs/agent-protocol.md, "Canary").
// It runs as a DaemonSet on the pod network, has no API-server access, and receives its peer
// list from the local agent through PUT /peers.
//
// It serves GET /ok, GET /large, GET /healthz, GET /metrics and PUT /peers on canary.port, and
// shuts down gracefully on SIGTERM or SIGINT. Peer, DNS and large-payload probing arrive in
// Phase 2 (see the TODO in package canary).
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
	"strconv"
	"syscall"

	"kubepulse.example.io/agent/internal/canary"
	"kubepulse.example.io/agent/internal/config"
	"kubepulse.example.io/agent/internal/httpserv"
	"kubepulse.example.io/agent/internal/version"
)

// Exit codes.
const (
	exitOK      = 0
	exitFailure = 1
	exitUsage   = 2
)

func main() {
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	// After the first signal, restore default handling so that a second one exits at once.
	context.AfterFunc(ctx, stop)
	os.Exit(run(ctx, config.Source{Args: os.Args[1:], Getenv: os.Getenv, ReadFile: os.ReadFile, Output: os.Stderr}))
}

// run loads the configuration, binds canary.port and serves until ctx is done. It returns the
// process exit code. Usage, configuration errors and logs go to src.Output.
func run(ctx context.Context, src config.Source) int {
	stderr := src.Output
	if stderr == nil {
		stderr = io.Discard
	}
	cfg, err := config.LoadCanary(src)
	if errors.Is(err, flag.ErrHelp) {
		return exitOK
	}
	if err != nil {
		_, _ = fmt.Fprintf(stderr, "kubepulse-canary: invalid configuration:\n%v\n", err)
		return exitUsage
	}
	logger := slog.New(slog.NewJSONHandler(stderr, &slog.HandlerOptions{Level: cfg.LogLevel}))
	logger.Info("starting kubepulse-canary", "version", version.Version, "commit", version.Commit, "config", cfg)

	srv, err := canary.New(canary.Options{
		LargePayloadBytes: cfg.LargePayloadBytes,
		HostIP:            cfg.HostIP,
		PeersToken:        cfg.PeersToken.Value(),
		Version:           version.Version,
		Commit:            version.Commit,
		Logger:            logger,
	})
	if err != nil {
		logger.Error("invalid canary options", "err", err)
		return exitFailure
	}

	// The canary listens on every interface of its pod network namespace: peers reach it on
	// its pod IP, and the local agent through the node-local veth.
	addr := net.JoinHostPort("", strconv.Itoa(cfg.Port))
	ln, err := (&net.ListenConfig{}).Listen(ctx, "tcp", addr)
	if err != nil {
		logger.Error("cannot listen", "addr", addr, "err", err)
		return exitFailure
	}
	if err := serve(ctx, srv.Handler(), ln, logger); err != nil {
		logger.Error("kubepulse-canary stopped with an error", "err", err)
		return exitFailure
	}
	logger.Info("kubepulse-canary stopped")
	return exitOK
}

// serve serves h on ln until ctx is done.
func serve(ctx context.Context, h http.Handler, ln net.Listener, logger *slog.Logger) error {
	logger.Info("peer, DNS and large-payload probing is not enabled in this build (Phase 2)")
	logger.Info("serving /ok, /large, /healthz, /metrics and PUT /peers", "addr", ln.Addr().String())
	return httpserv.Serve(ctx, httpserv.New(h, logger), ln, httpserv.ShutdownTimeout)
}
