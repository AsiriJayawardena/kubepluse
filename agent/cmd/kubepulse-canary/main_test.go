package main

import (
	"bytes"
	"context"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/netip"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"kubepulse.example.io/agent/internal/canary"
	"kubepulse.example.io/agent/internal/config"
)

func TestServeLifecycle(t *testing.T) {
	ln, err := (&net.ListenConfig{}).Listen(context.Background(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	srv, err := canary.New(canary.Options{LargePayloadBytes: 16, HostIP: netip.MustParseAddr("127.0.0.1"), Logger: logger})
	if err != nil {
		t.Fatalf("canary.New: %v", err)
	}
	prober := canary.NewProber(canary.ProberConfig{
		Targets:   canary.PeerTargets(srv, 8080),
		CrossNode: true, LargePayload: true, LargePayloadBytes: 16,
		Interval: time.Second, Timeout: 100 * time.Millisecond, Logger: logger,
	})
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- serve(ctx, srv.Handler(), ln, logger, prober) }()

	client := &http.Client{Timeout: 5 * time.Second}
	for _, path := range []string{"/ok", "/large", "/healthz", "/metrics"} {
		req, err := http.NewRequestWithContext(context.Background(), http.MethodGet, "http://"+ln.Addr().String()+path, nil)
		if err != nil {
			t.Fatalf("new request: %v", err)
		}
		resp, err := client.Do(req)
		if err != nil {
			t.Fatalf("GET %s: %v", path, err)
		}
		_ = resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			t.Errorf("GET %s = %d, want 200", path, resp.StatusCode)
		}
	}

	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Fatalf("serve: %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("serve did not stop after cancellation")
	}
}

// TestProberPanicKeepsServing checks that a panicking prober is restarted and /ok keeps answering.
func TestProberPanicKeepsServing(t *testing.T) {
	old := proberRestartDelay
	proberRestartDelay = time.Millisecond
	defer func() { proberRestartDelay = old }()

	ln, err := (&net.ListenConfig{}).Listen(context.Background(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	logger := slog.New(slog.NewTextHandler(io.Discard, nil))
	srv, err := canary.New(canary.Options{LargePayloadBytes: 16, HostIP: netip.MustParseAddr("127.0.0.1"), Logger: logger})
	if err != nil {
		t.Fatalf("canary.New: %v", err)
	}
	var calls atomic.Int32
	prober := canary.NewProber(canary.ProberConfig{
		Targets:  func() ([]string, bool) { calls.Add(1); panic("boom") },
		Interval: time.Second, Timeout: 100 * time.Millisecond, Logger: logger,
	})
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan error, 1)
	go func() { done <- serve(ctx, srv.Handler(), ln, logger, prober) }()
	deadline := time.Now().Add(5 * time.Second)
	for calls.Load() < 3 {
		if time.Now().After(deadline) {
			t.Fatal("prober not restarted after panics")
		}
		time.Sleep(time.Millisecond)
	}
	req, err := http.NewRequestWithContext(context.Background(), http.MethodGet, "http://"+ln.Addr().String()+"/ok", nil)
	if err != nil {
		t.Fatalf("new request: %v", err)
	}
	resp, err := (&http.Client{Timeout: 5 * time.Second}).Do(req)
	if err != nil {
		t.Fatalf("GET /ok: %v", err)
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Errorf("GET /ok = %d while the prober panics", resp.StatusCode)
	}
	cancel()
	select {
	case err := <-done:
		if err != nil {
			t.Errorf("serve: %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("serve did not stop")
	}
}

func TestRunExitCodes(t *testing.T) {
	tests := []struct {
		name       string
		args       []string
		env        map[string]string
		want       int
		wantStderr string
	}{
		{name: "help", args: []string{"-help"}, want: exitOK, wantStderr: "Usage of kubepulse-canary"},
		{name: "neither host IP nor token", want: exitUsage, wantStderr: "needs HOST_IP"},
		{name: "bad port", args: []string{"--port=0"}, env: map[string]string{"HOST_IP": "10.0.0.5"}, want: exitUsage, wantStderr: "port 0"},
		{
			name: "missing token file", env: map[string]string{"KUBEPULSE_PEERS_TOKEN_FILE": "/does/not/exist"},
			want: exitUsage, wantStderr: "read peers token file",
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			var stderr bytes.Buffer
			src := config.Source{
				Args:     tc.args,
				Getenv:   func(k string) string { return tc.env[k] },
				ReadFile: func(string) ([]byte, error) { return nil, net.ErrClosed },
				Output:   &stderr,
			}
			if got := run(context.Background(), src); got != tc.want {
				t.Fatalf("run = %d, want %d; stderr:\n%s", got, tc.want, stderr.String())
			}
			if !strings.Contains(stderr.String(), tc.wantStderr) {
				t.Errorf("stderr lacks %q:\n%s", tc.wantStderr, stderr.String())
			}
		})
	}
}
