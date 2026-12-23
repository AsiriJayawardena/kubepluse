package main

import (
	"context"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"strings"

	corev1client "k8s.io/client-go/kubernetes/typed/core/v1"

	"kubepulse.example.io/agent/internal/config"
	"kubepulse.example.io/agent/internal/kube"
	"kubepulse.example.io/agent/internal/storeaddr"
	"kubepulse.example.io/agent/internal/version"
)

// resolveCommand is the subcommand the store-endpoint init container runs (agent-protocol.md,
// Channels, "Remote-write address").
const resolveCommand = "resolve-remote-write"

// newServicesClient returns the client the subcommand reads the store's Service with: the main
// client of kube.NewClients over the in-cluster configuration. Tests replace it.
var newServicesClient = func() (corev1client.ServicesGetter, error) {
	cfg, err := newRESTConfig()
	if err != nil {
		return nil, err
	}
	c, err := kube.NewClients(cfg, "kubepulse-agent/"+version.Version)
	if err != nil {
		return nil, err
	}
	return c.Core, nil
}

// dispatch runs the subcommand named by the first argument, or the agent.
func dispatch(ctx context.Context, args []string, getenv func(string) string, stderr io.Writer) int {
	if len(args) > 0 && args[0] == resolveCommand {
		return runResolve(ctx, args[1:], stderr)
	}
	return run(ctx, args, getenv, stderr)
}

// runResolve writes the otelcol remote-write URL to --out: by the store Service's ClusterIP when
// the Service allows it, else --url as given. It returns exitOK in every case, including invalid
// arguments and a panic, so the init container never blocks the agent container (and its heartbeat).
func runResolve(ctx context.Context, args []string, stderr io.Writer) (code int) {
	fs := flag.NewFlagSet("kubepulse-agent "+resolveCommand, flag.ContinueOnError)
	fs.SetOutput(stderr)
	namespace := fs.String("namespace", "", "namespace of the metrics store's Service (required)")
	service := fs.String("service", "", "name of the metrics store's Service (required)")
	rawURL := fs.String("url", "", "the remote-write URL by DNS name; written as given when the Service cannot be used (required)")
	out := fs.String("out", "", "file to write the URL to, atomically and without a trailing newline (required)")
	timeout := fs.Duration("timeout", storeaddr.DefaultTimeout, "bound on the Service lookup")
	level := fs.String("log-level", "info", "debug, info, warn or error")
	fs.Usage = func() {
		_, _ = fmt.Fprintf(fs.Output(), "Usage: kubepulse-agent %s --namespace NS --service NAME --url URL --out FILE [--timeout 10s]\n", resolveCommand)
		fs.PrintDefaults()
		_, _ = fmt.Fprintln(fs.Output(), "\nIt always exits 0: any problem leaves --url in --out and is logged.")
	}
	parseErr := fs.Parse(args)
	if errors.Is(parseErr, flag.ErrHelp) {
		return exitOK
	}
	lvl, lvlErr := config.ParseLogLevel(*level)
	logger := slog.New(slog.NewJSONHandler(stderr, &slog.HandlerOptions{Level: lvl})).With("command", resolveCommand)
	defer func() {
		if r := recover(); r != nil {
			logger.Error("resolve-remote-write panicked; writing the URL as given", "panic", fmt.Sprint(r))
			res := storeaddr.Result{URL: strings.TrimSpace(*rawURL), Mode: storeaddr.ModeDNS, Reason: storeaddr.ReasonPanic}
			writeResult(logger, res, *namespace, *service, *out)
			code = exitOK
		}
	}()

	var problems []error
	if parseErr != nil {
		problems = append(problems, parseErr)
	}
	if fs.NArg() > 0 {
		problems = append(problems, fmt.Errorf("unexpected arguments %q", fs.Args()))
	}
	if lvlErr != nil {
		problems = append(problems, lvlErr)
	}
	for _, f := range []struct{ name, value string }{{"namespace", *namespace}, {"service", *service}, {"url", *rawURL}, {"out", *out}} {
		if strings.TrimSpace(f.value) == "" {
			problems = append(problems, fmt.Errorf("--%s is required", f.name))
		}
	}
	if *timeout <= 0 {
		problems = append(problems, fmt.Errorf("--timeout %v is not positive", *timeout))
	}

	var res storeaddr.Result
	switch {
	case len(problems) > 0:
		logger.Error("invalid arguments", "err", errors.Join(problems...))
		res = storeaddr.Result{URL: strings.TrimSpace(*rawURL), Mode: storeaddr.ModeDNS, Reason: storeaddr.ReasonInvalidArguments}
	default:
		lctx, cancel := context.WithTimeout(ctx, *timeout)
		defer cancel()
		services, err := newServicesClient()
		if err != nil {
			logger.Debug("no API client", "err", err)
		}
		// Resolve treats a nil client as no_api_client.
		res = storeaddr.Resolve(lctx, services, *namespace, *service, *rawURL)
	}
	writeResult(logger, res, *namespace, *service, *out)
	return exitOK
}

// writeResult logs the one resolved line and writes res.URL to out.
func writeResult(logger *slog.Logger, res storeaddr.Result, namespace, service, out string) {
	attrs := []any{"mode", res.Mode, "namespace", namespace, "service", service, "attempts", res.Attempts}
	if res.Mode == storeaddr.ModeDNS {
		attrs = append(attrs, "reason", res.Reason)
	}
	logger.Info("remote-write address resolved", attrs...)
	if res.ClusterIP.IsValid() {
		logger.Debug("remote-write address", "cluster_ip", res.ClusterIP.String())
	}
	if out == "" || res.URL == "" {
		logger.Error("nothing written: --out or --url is missing; the otelcol sidecar cannot start until the pod is recreated")
		return
	}
	if err := storeaddr.WriteFile(out, res.URL); err != nil {
		logger.Error("cannot write the remote-write address file; the otelcol sidecar cannot start until the pod is recreated",
			"out", out, "err", err)
	}
}
