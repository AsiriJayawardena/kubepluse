package health

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
)

func get(t *testing.T, h http.Handler) *httptest.ResponseRecorder {
	t.Helper()
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/", nil))
	return rec
}

func TestLive(t *testing.T) {
	rec := get(t, Live())
	if rec.Code != http.StatusOK || rec.Body.String() != "ok\n" {
		t.Fatalf("Live: %d %q, want 200 \"ok\\n\"", rec.Code, rec.Body.String())
	}
	if got := rec.Header().Get("Cache-Control"); got != "no-store" {
		t.Errorf("Cache-Control %q, want no-store", got)
	}
}

func TestReadiness(t *testing.T) {
	var r Readiness
	steps := []struct {
		set      *bool
		wantCode int
		wantBody string
	}{
		{nil, http.StatusServiceUnavailable, "not ready\n"},
		{ptr(true), http.StatusOK, "ok\n"},
		{ptr(false), http.StatusServiceUnavailable, "not ready\n"},
	}
	for i, s := range steps {
		if s.set != nil {
			r.Set(*s.set)
		}
		rec := get(t, r.Handler())
		if rec.Code != s.wantCode || rec.Body.String() != s.wantBody {
			t.Errorf("step %d: %d %q, want %d %q", i, rec.Code, rec.Body.String(), s.wantCode, s.wantBody)
		}
	}
}

func ptr(b bool) *bool { return &b }
