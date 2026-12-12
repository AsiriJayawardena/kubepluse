package main

import (
	"bytes"
	"context"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"kubepulse.example.io/agent/internal/health"
	"kubepulse.example.io/agent/internal/metrics"
	"kubepulse.example.io/agent/internal/version"
)

func discard() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

func TestHandler(t *testing.T) {
	var ready health.Readiness
	h := newHandler(&ready, discard())
	get := func(method, path string) *httptest.ResponseRecorder {
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, httptest.NewRequestWithContext(context.Background(), method, path, nil))
		return rec
	}

	if rec := get(http.MethodGet, "/healthz"); rec.Code != http.StatusOK {
		t.Errorf("GET /healthz = %d, want 200", rec.Code)
	}
	if rec := get(http.MethodGet, "/readyz"); rec.Code != http.StatusServiceUnavailable {
		t.Errorf("GET /readyz before ready = %d, want 503", rec.Code)
	}
	ready.Set(true)
	if rec := get(http.MethodGet, "/readyz"); rec.Code != http.StatusOK {
		t.Errorf("GET /readyz when ready = %d, want 200", rec.Code)
	}

	rec := get(http.MethodGet, "/metrics")
	if rec.Code != http.StatusOK {
		t.Fatalf("GET /metrics = %d, want 200", rec.Code)
	}
	if got := rec.Header().Get("Content-Type"); got != metrics.ContentType {
		t.Errorf("Content-Type %q, want %q", got, metrics.ContentType)
	}
	want := `kubepulse_agent_build_info{version="` + version.Version + `",commit="` + version.Commit + `"} 1` + "\n"
	if !strings.Contains(rec.Body.String(), want) {
		t.Errorf("/metrics lacks %q:\n%s", want, rec.Body.String())
	}

	if rec := get(http.MethodPost, "/metrics"); rec.Code != http.StatusMethodNotAllowed {
		t.Errorf("POST /metrics = %d, want 405", rec.Code)
	}
	if rec := get(http.MethodGet, "/"); rec.Code != http.StatusNotFound {
		t.Errorf("GET / = %d, want 404", rec.Code)
	}
}

func TestServeLifecycle(t *testing.T) {
	ln, err := (&net.ListenConfig{}).Listen(context.Background(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	var logs bytes.Buffer
	logger := slog.New(slog.NewJSONHandler(&logs, nil))
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- serve(ctx, ln, logger) }()

	client := &http.Client{Timeout: 5 * time.Second}
	status := func(path string) int {
		req, err := http.NewRequestWithContext(context.Background(), http.MethodGet, "http://"+ln.Addr().String()+path, nil)
		if err != nil {
			t.Fatalf("new request: %v", err)
		}
		resp, err := client.Do(req)
		if err != nil {
			t.Fatalf("GET %s: %v", path, err)
		}
		_ = resp.Body.Close()
		return resp.StatusCode
	}
	for _, path := range []string{"/healthz", "/readyz", "/metrics"} {
		if code := status(path); code != http.StatusOK {
			t.Errorf("GET %s = %d, want 200", path, code)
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
	if !strings.Contains(logs.String(), `"pending":["heartbeat","facts","probes","peers","logtpl","window","report"]`) {
		t.Errorf("logs do not list the pending sub-systems:\n%s", logs.String())
	}
}

func TestRunExitCodes(t *testing.T) {
	busy, err := (&net.ListenConfig{}).Listen(context.Background(), "tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen: %v", err)
	}
	defer func() { _ = busy.Close() }()

	env := func(vars map[string]string) func(string) string {
		return func(k string) string { return vars[k] }
	}
	tests := []struct {
		name       string
		args       []string
		env        map[string]string
		want       int
		wantStderr string
	}{
		{name: "help", args: []string{"-h"}, want: exitOK, wantStderr: "Usage of kubepulse-agent"},
		{name: "missing node name", want: exitUsage, wantStderr: "node name is required"},
		{name: "bad flag", args: []string{"--bogus"}, env: map[string]string{"NODE_NAME": "worker-1"}, want: exitUsage},
		{
			name: "metrics address in use",
			args: []string{"--metrics-addr=" + busy.Addr().String()},
			env:  map[string]string{"NODE_NAME": "worker-1"},
			want: exitFailure, wantStderr: "cannot listen on the metrics address",
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			var stderr bytes.Buffer
			if got := run(context.Background(), tc.args, env(tc.env), &stderr); got != tc.want {
				t.Fatalf("run = %d, want %d; stderr:\n%s", got, tc.want, stderr.String())
			}
			if !strings.Contains(stderr.String(), tc.wantStderr) {
				t.Errorf("stderr lacks %q:\n%s", tc.wantStderr, stderr.String())
			}
		})
	}
}
