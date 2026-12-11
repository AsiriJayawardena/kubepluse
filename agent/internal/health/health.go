// Package health serves liveness (/healthz) and readiness (/readyz) endpoints.
package health

import (
	"net/http"
	"sync/atomic"
)

// Live returns a handler that answers 200 "ok" whenever the process can serve HTTP.
func Live() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		write(w, http.StatusOK, "ok\n")
	})
}

// Readiness is a readiness flag. The zero value is not ready.
//
// TODO(phase-2): in the agent, become ready only after the first heartbeat attempt, so a
// DaemonSet rollout (maxUnavailable 10%) waits for a working control channel.
type Readiness struct {
	ready atomic.Bool
}

// Set marks the process ready or not ready.
func (r *Readiness) Set(ready bool) { r.ready.Store(ready) }

// Ready reports whether the process is ready.
func (r *Readiness) Ready() bool { return r.ready.Load() }

// Handler answers 200 "ok" when ready and 503 "not ready" otherwise.
func (r *Readiness) Handler() http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		if r.Ready() {
			write(w, http.StatusOK, "ok\n")
			return
		}
		write(w, http.StatusServiceUnavailable, "not ready\n")
	})
}

func write(w http.ResponseWriter, code int, body string) {
	h := w.Header()
	h.Set("Content-Type", "text/plain; charset=utf-8")
	h.Set("Cache-Control", "no-store")
	w.WriteHeader(code)
	_, _ = w.Write([]byte(body))
}
