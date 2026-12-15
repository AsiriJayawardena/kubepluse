// Command kubepulse-canary is the KubePulse canary (docs/specs/agent-protocol.md, "Canary").
// It runs as a DaemonSet on the pod network, has no API-server access, and receives its peer
// list from the local agent through PUT /peers.
//
// It serves GET /ok, GET /large, GET /healthz, GET /metrics and PUT /peers on canary.port, probes
// its peers, DNS and one peer's large payload every probe interval, and shuts down gracefully on
// SIGTERM or SIGINT.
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
	"sync"
	"syscall"
	"time"

	"kubepulse.example.io/agent/internal/canary"
	"kubepulse.example.io/agent/internal/config"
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

	var prober *canary.Prober
	srv, err := canary.New(canary.Options{
		LargePayloadBytes: cfg.LargePayloadBytes,
		HostIP:            cfg.HostIP,
		PeersToken:        cfg.PeersToken.Value(),
		Version:           version.Version,
		Commit:            version.Commit,
		Metrics:           func() []metrics.Family { return prober.Families() },
		Logger:            logger,
	})
	if err != nil {
		logger.Error("invalid canary options", "err", err)
		return exitFailure
	}
	prober = canary.NewProber(canary.ProberConfig{
		NodeName:          cfg.NodeName,
		Targets:           canary.PeerTargets(srv, cfg.Port),
		CrossNode:         cfg.Probes.CrossNodeEnabled,
		DNS:               cfg.DNSEnabled,
		LargePayload:      cfg.LargePayloadEnabled,
		DNSNames:          cfg.DNSNames,
		LargePayloadBytes: cfg.LargePayloadBytes,
		Interval:          cfg.Probes.Interval(),
		Timeout:           cfg.Probes.Timeout(),
		Logger:            logger.With("subsystem", "prober"),
	})

	// The canary listens on every interface of its pod network namespace: peers reach it on
	// its pod IP, and the local agent through the node-local veth.
	addr := net.JoinHostPort("", strconv.Itoa(cfg.Port))
	ln, err := (&net.ListenConfig{}).Listen(ctx, "tcp", addr)
	if err != nil {
		logger.Error("cannot listen", "addr", addr, "err", err)
		return exitFailure
	}
	if err := serve(ctx, srv.Handler(), ln, logger, prober); err != nil {
		logger.Error("kubepulse-canary stopped with an error", "err", err)
		return exitFailure
	}
	logger.Info("kubepulse-canary stopped")
	return exitOK
}

// proberRestartDelay is the pause before a prober that panicked is restarted.
var proberRestartDelay = 5 * time.Second

// serve runs the prober and serves h on ln until ctx is done. A panicking prober is logged and
// restarted, so /ok keeps answering the other canaries.
func serve(ctx context.Context, h http.Handler, ln net.Listener, logger *slog.Logger, prober *canary.Prober) error {
	var wg sync.WaitGroup
	wg.Add(1)
	go func() {
		defer wg.Done()
		for ctx.Err() == nil {
			func() {
				defer func() {
					if r := recover(); r != nil {
						logger.Error("prober panicked; restarting", "panic", fmt.Sprint(r))
					}
				}()
				prober.Run(ctx)
			}()
			select {
			case <-ctx.Done():
			case <-time.After(proberRestartDelay):
			}
		}
	}()
	logger.Info("probing peers, DNS and large payloads", "probes", prober.String())
	logger.Info("serving /ok, /large, /healthz, /metrics and PUT /peers", "addr", ln.Addr().String())
	err := httpserv.Serve(ctx, httpserv.New(h, logger), ln, httpserv.ShutdownTimeout)
	wg.Wait()
	return err
}
