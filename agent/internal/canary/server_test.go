package canary

import (
	"context"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"net/netip"
	"slices"
	"strconv"
	"strings"
	"sync"
	"testing"

	"kubepulse.example.io/agent/internal/metrics"
)

const (
	hostIP     = "10.0.0.5"
	fromHost   = hostIP + ":40123"
	otherNode  = "10.0.0.6:40123"
	peersToken = "test-peers-token-aaaaaaaaaaaaaaaa"
)

func newServer(t *testing.T, mutate func(*Options)) *Server {
	t.Helper()
	opts := Options{
		LargePayloadBytes: 65536,
		HostIP:            netip.MustParseAddr(hostIP),
		Version:           "v-test",
		Commit:            "c-test",
		Logger:            slog.New(slog.NewTextHandler(io.Discard, nil)),
	}
	if mutate != nil {
		mutate(&opts)
	}
	s, err := New(opts)
	if err != nil {
		t.Fatalf("New: %v", err)
	}
	return s
}

type request struct {
	method  string
	target  string
	remote  string
	headers map[string]string
	body    string
}

func serve(h http.Handler, req request) *httptest.ResponseRecorder {
	r := httptest.NewRequestWithContext(context.Background(), req.method, req.target, strings.NewReader(req.body))
	if req.remote != "" {
		r.RemoteAddr = req.remote
	}
	for k, v := range req.headers {
		r.Header.Set(k, v)
	}
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, r)
	return rec
}

func jsonHeaders(extra ...string) map[string]string {
	h := map[string]string{"Content-Type": "application/json"}
	for i := 0; i+1 < len(extra); i += 2 {
		h[extra[i]] = extra[i+1]
	}
	return h
}

func putPeers(body string) request {
	return request{method: http.MethodPut, target: "/peers", remote: fromHost, headers: jsonHeaders(), body: body}
}

func TestOK(t *testing.T) {
	rec := serve(newServer(t, nil).Handler(), request{method: http.MethodGet, target: "/ok"})
	if rec.Code != http.StatusOK || rec.Body.String() != "ok" {
		t.Fatalf("GET /ok = %d %q, want 200 \"ok\"", rec.Code, rec.Body.String())
	}
	if got := rec.Header().Get("Content-Length"); got != "2" {
		t.Errorf("Content-Length %q, want 2", got)
	}
}

func TestLarge(t *testing.T) {
	for _, size := range []int{1, 9000, 65536} {
		t.Run(strconv.Itoa(size), func(t *testing.T) {
			s := newServer(t, func(o *Options) { o.LargePayloadBytes = size })
			rec := serve(s.Handler(), request{method: http.MethodGet, target: "/large"})
			if rec.Code != http.StatusOK {
				t.Fatalf("GET /large = %d, want 200", rec.Code)
			}
			if rec.Body.Len() != size {
				t.Fatalf("body is %d bytes, want %d", rec.Body.Len(), size)
			}
			if got := rec.Header().Get("Content-Length"); got != strconv.Itoa(size) {
				t.Errorf("Content-Length %q, want %d", got, size)
			}
			if got := rec.Header().Get("Content-Type"); got != "application/octet-stream" {
				t.Errorf("Content-Type %q, want application/octet-stream", got)
			}
			want := strings.Repeat(payloadAlphabet, size/len(payloadAlphabet)+1)[:size]
			if rec.Body.String() != want {
				t.Errorf("payload does not repeat the alphabet; starts %q", rec.Body.String()[:min(size, 40)])
			}
		})
	}
}

func TestHealthz(t *testing.T) {
	rec := serve(newServer(t, nil).Handler(), request{method: http.MethodGet, target: "/healthz"})
	if rec.Code != http.StatusOK || rec.Body.String() != "ok\n" {
		t.Fatalf("GET /healthz = %d %q, want 200 \"ok\\n\"", rec.Code, rec.Body.String())
	}
}

func TestRouting(t *testing.T) {
	h := newServer(t, nil).Handler()
	tests := []struct {
		method, target string
		wantCode       int
		wantAllow      string
	}{
		{http.MethodPost, "/ok", http.StatusMethodNotAllowed, "GET, HEAD"},
		{http.MethodPut, "/large", http.StatusMethodNotAllowed, "GET, HEAD"},
		{http.MethodDelete, "/metrics", http.StatusMethodNotAllowed, "GET, HEAD"},
		{http.MethodGet, "/peers", http.StatusMethodNotAllowed, "PUT"},
		{http.MethodPost, "/peers", http.StatusMethodNotAllowed, "PUT"},
		{http.MethodGet, "/", http.StatusNotFound, ""},
		{http.MethodGet, "/readyz", http.StatusNotFound, ""},
	}
	for _, tc := range tests {
		t.Run(tc.method+" "+tc.target, func(t *testing.T) {
			rec := serve(h, request{method: tc.method, target: tc.target, remote: fromHost})
			if rec.Code != tc.wantCode {
				t.Fatalf("status %d, want %d", rec.Code, tc.wantCode)
			}
			if got := rec.Header().Get("Allow"); got != tc.wantAllow {
				t.Errorf("Allow %q, want %q", got, tc.wantAllow)
			}
		})
	}
}

func TestPutPeersAccepted(t *testing.T) {
	tests := []struct {
		name    string
		req     request
		want    []string
		wantLen int // used instead of want for generated lists
	}{
		{
			name: "IPv4 and IPv6, sorted",
			req:  putPeers(`{"peers": ["10.244.2.7", "fd00:10:244::3", "10.244.1.5"]}`),
			want: []string{"10.244.1.5", "10.244.2.7", "fd00:10:244::3"},
		},
		{
			name: "duplicates and IPv4-mapped forms collapse",
			req:  putPeers(`{"peers": ["10.244.1.5", "::ffff:10.244.1.5", "10.244.1.5"]}`),
			want: []string{"10.244.1.5"},
		},
		{name: "empty list", req: putPeers(`{"peers": []}`), want: []string{}},
		{
			name: "source is the host IP in IPv4-mapped form",
			req: request{method: http.MethodPut, target: "/peers", remote: "[::ffff:10.0.0.5]:40123",
				headers: jsonHeaders(), body: `{"peers": ["10.244.1.5"]}`},
			want: []string{"10.244.1.5"},
		},
		{
			name: "content type with parameters",
			req: request{method: http.MethodPut, target: "/peers", remote: fromHost,
				headers: jsonHeaders("Content-Type", "application/json; charset=utf-8"), body: `{"peers": ["10.244.1.5"]}`},
			want: []string{"10.244.1.5"},
		},
		{name: "exactly the maximum", req: putPeers(peerList(MaxPeers)), wantLen: MaxPeers},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			s := newServer(t, nil)
			if _, ok := s.Peers(); ok {
				t.Fatal("Peers reports a list before any PUT")
			}
			rec := serve(s.Handler(), tc.req)
			if rec.Code != http.StatusNoContent {
				t.Fatalf("status %d (%q), want 204", rec.Code, rec.Body.String())
			}
			got, ok := s.Peers()
			if !ok {
				t.Fatal("Peers reports no list after an accepted PUT")
			}
			if tc.want == nil {
				if len(got) != tc.wantLen {
					t.Fatalf("%d peers, want %d", len(got), tc.wantLen)
				}
				return
			}
			if !slices.Equal(addrStrings(got), tc.want) {
				t.Fatalf("peers %v, want %v", got, tc.want)
			}
		})
	}
}

func TestPutPeersRejected(t *testing.T) {
	const seeded = `{"peers": ["10.244.9.9"]}`
	tests := []struct {
		name       string
		req        request
		wantCode   int
		wantResult string
		wantBody   string // substring of the response body
		notInBody  string // request content that must not be echoed
	}{
		{
			name:     "other source address",
			req:      request{method: http.MethodPut, target: "/peers", remote: otherNode, headers: jsonHeaders(), body: `{"peers": []}`},
			wantCode: http.StatusForbidden, wantResult: "forbidden", wantBody: "host IP",
		},
		{
			name:     "loopback source",
			req:      request{method: http.MethodPut, target: "/peers", remote: "127.0.0.1:40123", headers: jsonHeaders(), body: `{"peers": []}`},
			wantCode: http.StatusForbidden, wantResult: "forbidden",
		},
		{
			name: "forwarding headers are ignored",
			req: request{method: http.MethodPut, target: "/peers", remote: otherNode,
				headers: jsonHeaders("X-Forwarded-For", hostIP, "X-Real-Ip", hostIP), body: `{"peers": []}`},
			wantCode: http.StatusForbidden, wantResult: "forbidden",
		},
		{
			name:     "unparsable source address",
			req:      request{method: http.MethodPut, target: "/peers", remote: "pipe", headers: jsonHeaders(), body: `{"peers": []}`},
			wantCode: http.StatusForbidden, wantResult: "forbidden",
		},
		{
			name: "bearer token is not accepted in host-IP mode",
			req: request{method: http.MethodPut, target: "/peers", remote: otherNode,
				headers: jsonHeaders("Authorization", "Bearer "+peersToken), body: `{"peers": []}`},
			wantCode: http.StatusForbidden, wantResult: "forbidden",
		},
		{
			name:     "missing content type",
			req:      request{method: http.MethodPut, target: "/peers", remote: fromHost, body: `{"peers": []}`},
			wantCode: http.StatusUnsupportedMediaType, wantResult: "invalid",
		},
		{
			name: "wrong content type",
			req: request{method: http.MethodPut, target: "/peers", remote: fromHost,
				headers: map[string]string{"Content-Type": "text/plain"}, body: `{"peers": []}`},
			wantCode: http.StatusUnsupportedMediaType, wantResult: "invalid",
		},
		{name: "empty body", req: putPeers(""), wantCode: http.StatusBadRequest, wantResult: "invalid"},
		{name: "malformed JSON", req: putPeers(`{"peers": [`), wantCode: http.StatusBadRequest, wantResult: "invalid"},
		{name: "not an object", req: putPeers(`["10.244.1.5"]`), wantCode: http.StatusBadRequest, wantResult: "invalid"},
		{
			name:     "unknown field",
			req:      putPeers(`{"peers": [], "secretField": 1}`),
			wantCode: http.StatusBadRequest, wantResult: "invalid", notInBody: "secretField",
		},
		{name: "peers missing", req: putPeers(`{}`), wantCode: http.StatusBadRequest, wantResult: "invalid", wantBody: `"peers" is required`},
		{name: "peers null", req: putPeers(`{"peers": null}`), wantCode: http.StatusBadRequest, wantResult: "invalid", wantBody: `"peers" is required`},
		{name: "peers not a list", req: putPeers(`{"peers": "10.244.1.5"}`), wantCode: http.StatusBadRequest, wantResult: "invalid"},
		{name: "peer not a string", req: putPeers(`{"peers": [167772165]}`), wantCode: http.StatusBadRequest, wantResult: "invalid"},
		{name: "trailing object", req: putPeers(`{"peers": []} {"peers": []}`), wantCode: http.StatusBadRequest, wantResult: "invalid"},
		{name: "trailing garbage", req: putPeers(`{"peers": []} x`), wantCode: http.StatusBadRequest, wantResult: "invalid"},
		{
			name:     "host name",
			req:      putPeers(`{"peers": ["10.244.1.5", "evil.example.com"]}`),
			wantCode: http.StatusBadRequest, wantResult: "invalid", wantBody: "peers[1] is not an IP literal", notInBody: "evil.example.com",
		},
		{name: "CIDR", req: putPeers(`{"peers": ["10.244.0.0/16"]}`), wantCode: http.StatusBadRequest, wantResult: "invalid", wantBody: "peers[0] is not an IP literal"},
		{name: "IP with port", req: putPeers(`{"peers": ["10.244.1.5:8080"]}`), wantCode: http.StatusBadRequest, wantResult: "invalid", wantBody: "not an IP literal"},
		{name: "IPv4 with leading zeros", req: putPeers(`{"peers": ["010.244.1.5"]}`), wantCode: http.StatusBadRequest, wantResult: "invalid", wantBody: "not an IP literal"},
		{name: "IPv6 zone", req: putPeers(`{"peers": ["fe80::1%eth0"]}`), wantCode: http.StatusBadRequest, wantResult: "invalid", wantBody: "not an IP literal"},
		{name: "empty string", req: putPeers(`{"peers": [""]}`), wantCode: http.StatusBadRequest, wantResult: "invalid", wantBody: "not an IP literal"},
		{name: "unspecified", req: putPeers(`{"peers": ["0.0.0.0"]}`), wantCode: http.StatusBadRequest, wantResult: "invalid", wantBody: "not a unicast pod address"},
		{name: "loopback", req: putPeers(`{"peers": ["127.0.0.1"]}`), wantCode: http.StatusBadRequest, wantResult: "invalid", wantBody: "not a unicast pod address"},
		{name: "mapped loopback", req: putPeers(`{"peers": ["::ffff:127.0.0.1"]}`), wantCode: http.StatusBadRequest, wantResult: "invalid", wantBody: "not a unicast pod address"},
		{name: "multicast", req: putPeers(`{"peers": ["ff02::1"]}`), wantCode: http.StatusBadRequest, wantResult: "invalid", wantBody: "not a unicast pod address"},
		{
			name:     "too many peers",
			req:      putPeers(peerList(MaxPeers + 1)),
			wantCode: http.StatusBadRequest, wantResult: "invalid", wantBody: "5001 peers exceed the limit of 5000",
		},
		{
			name:     "body too large",
			req:      putPeers(`{"peers": [` + strings.Repeat(" ", MaxBodyBytes) + `]}`),
			wantCode: http.StatusRequestEntityTooLarge, wantResult: "invalid",
		},
		{
			name: "declared length too large",
			req: request{method: http.MethodPut, target: "/peers", remote: fromHost,
				headers: jsonHeaders("Content-Length", strconv.Itoa(MaxBodyBytes+1)), body: `{"peers": []}`},
			wantCode: http.StatusRequestEntityTooLarge, wantResult: "invalid",
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			s := newServer(t, nil)
			h := s.Handler()
			if rec := serve(h, putPeers(seeded)); rec.Code != http.StatusNoContent {
				t.Fatalf("seeding PUT: status %d", rec.Code)
			}
			req := tc.req
			if req.headers["Content-Length"] != "" {
				// httptest derives ContentLength from the body; override it to simulate a
				// client that declares a larger body.
				rec := httptest.NewRecorder()
				r := httptest.NewRequestWithContext(context.Background(), req.method, req.target, strings.NewReader(req.body))
				r.RemoteAddr = req.remote
				r.Header.Set("Content-Type", "application/json")
				r.ContentLength = MaxBodyBytes + 1
				h.ServeHTTP(rec, r)
				checkRejection(t, s, rec, tc.wantCode, tc.wantResult, tc.wantBody, tc.notInBody)
				return
			}
			checkRejection(t, s, serve(h, req), tc.wantCode, tc.wantResult, tc.wantBody, tc.notInBody)
		})
	}
}

func checkRejection(t *testing.T, s *Server, rec *httptest.ResponseRecorder, code int, result, body, notInBody string) {
	t.Helper()
	if rec.Code != code {
		t.Fatalf("status %d (%q), want %d", rec.Code, rec.Body.String(), code)
	}
	if body != "" && !strings.Contains(rec.Body.String(), body) {
		t.Errorf("body %q does not contain %q", rec.Body.String(), body)
	}
	if notInBody != "" && strings.Contains(rec.Body.String(), notInBody) {
		t.Errorf("body %q echoes request content %q", rec.Body.String(), notInBody)
	}
	if got, _ := s.Peers(); !slices.Equal(addrStrings(got), []string{"10.244.9.9"}) {
		t.Errorf("a rejected PUT changed the peer list to %v", got)
	}
	if got := s.updates[resultIndex(t, result)].Load(); got != 1 {
		t.Errorf("result %q counted %d times, want 1", result, got)
	}
	if got := s.updates[resultAccepted].Load(); got != 1 {
		t.Errorf("accepted counted %d times, want 1 (the seed)", got)
	}
}

func TestPutPeersTokenMode(t *testing.T) {
	body := `{"peers": ["10.244.1.5"]}`
	tests := []struct {
		name       string
		remote     string
		auth       string // Authorization header; "" sends none
		target     string
		wantCode   int
		wantResult string
	}{
		{name: "token from any source", remote: "10.9.9.9:5000", auth: "Bearer " + peersToken, wantCode: http.StatusNoContent, wantResult: "accepted"},
		{name: "token from the host IP", remote: fromHost, auth: "Bearer " + peersToken, wantCode: http.StatusNoContent, wantResult: "accepted"},
		{name: "scheme is case-insensitive", remote: otherNode, auth: "bearer " + peersToken, wantCode: http.StatusNoContent, wantResult: "accepted"},
		{name: "host IP without token", remote: fromHost, wantCode: http.StatusUnauthorized, wantResult: "unauthorized"},
		{name: "wrong token", remote: fromHost, auth: "Bearer " + strings.Repeat("x", len(peersToken)), wantCode: http.StatusUnauthorized, wantResult: "unauthorized"},
		{name: "token prefix", remote: fromHost, auth: "Bearer " + peersToken[:len(peersToken)-1], wantCode: http.StatusUnauthorized, wantResult: "unauthorized"},
		{name: "token with suffix", remote: fromHost, auth: "Bearer " + peersToken + "x", wantCode: http.StatusUnauthorized, wantResult: "unauthorized"},
		{name: "basic scheme", remote: fromHost, auth: "Basic " + peersToken, wantCode: http.StatusUnauthorized, wantResult: "unauthorized"},
		{name: "scheme only", remote: fromHost, auth: "Bearer", wantCode: http.StatusUnauthorized, wantResult: "unauthorized"},
		{name: "empty token", remote: fromHost, auth: "Bearer ", wantCode: http.StatusUnauthorized, wantResult: "unauthorized"},
		{name: "raw token", remote: fromHost, auth: peersToken, wantCode: http.StatusUnauthorized, wantResult: "unauthorized"},
		{
			name: "token in the query string", remote: fromHost, target: "/peers?token=" + peersToken,
			wantCode: http.StatusUnauthorized, wantResult: "unauthorized",
		},
	}
	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			s := newServer(t, func(o *Options) { o.PeersToken = peersToken })
			target := tc.target
			if target == "" {
				target = "/peers"
			}
			headers := jsonHeaders()
			if tc.auth != "" {
				headers["Authorization"] = tc.auth
			}
			rec := serve(s.Handler(), request{method: http.MethodPut, target: target, remote: tc.remote, headers: headers, body: body})
			if rec.Code != tc.wantCode {
				t.Fatalf("status %d (%q), want %d", rec.Code, rec.Body.String(), tc.wantCode)
			}
			if got := s.updates[resultIndex(t, tc.wantResult)].Load(); got != 1 {
				t.Errorf("result %q counted %d times, want 1", tc.wantResult, got)
			}
			_, ok := s.Peers()
			if accepted := tc.wantCode == http.StatusNoContent; ok != accepted {
				t.Errorf("peer list stored = %v, want %v", ok, accepted)
			}
			if tc.wantCode == http.StatusUnauthorized {
				if got := rec.Header().Get("WWW-Authenticate"); !strings.HasPrefix(got, "Bearer") {
					t.Errorf("WWW-Authenticate %q, want a Bearer challenge", got)
				}
				if strings.Contains(rec.Body.String(), peersToken) {
					t.Errorf("response reveals the token")
				}
			}
		})
	}
}

func TestMetrics(t *testing.T) {
	s := newServer(t, nil)
	h := s.Handler()
	scrape := func() string {
		t.Helper()
		rec := serve(h, request{method: http.MethodGet, target: "/metrics"})
		if rec.Code != http.StatusOK {
			t.Fatalf("GET /metrics = %d", rec.Code)
		}
		if got := rec.Header().Get("Content-Type"); got != metrics.ContentType {
			t.Fatalf("Content-Type %q, want %q", got, metrics.ContentType)
		}
		return rec.Body.String()
	}
	expect := func(text string, lines ...string) {
		t.Helper()
		for _, l := range lines {
			if !strings.Contains(text, l+"\n") {
				t.Errorf("exposition lacks %q:\n%s", l, text)
			}
		}
	}

	expect(scrape(),
		`kubepulse_canary_build_info{version="v-test",commit="c-test"} 1`,
		`kubepulse_canary_peers 0`,
		`kubepulse_canary_peer_updates_total{result="accepted"} 0`,
		`kubepulse_canary_peer_updates_total{result="unauthorized"} 0`,
		`kubepulse_canary_peer_updates_total{result="forbidden"} 0`,
		`kubepulse_canary_peer_updates_total{result="invalid"} 0`,
	)

	serve(h, putPeers(`{"peers": ["10.244.1.5", "10.244.2.7", "10.244.3.9"]}`))
	serve(h, request{method: http.MethodPut, target: "/peers", remote: otherNode, headers: jsonHeaders(), body: `{"peers": []}`})
	serve(h, putPeers(`{"peers": ["nope"]}`))
	expect(scrape(),
		`kubepulse_canary_peers 3`,
		`kubepulse_canary_peer_updates_total{result="accepted"} 1`,
		`kubepulse_canary_peer_updates_total{result="forbidden"} 1`,
		`kubepulse_canary_peer_updates_total{result="invalid"} 1`,
	)
}

func TestPeersReturnsACopy(t *testing.T) {
	s := newServer(t, nil)
	serve(s.Handler(), putPeers(`{"peers": ["10.244.1.5"]}`))
	got, _ := s.Peers()
	got[0] = netip.MustParseAddr("10.244.200.200")
	again, _ := s.Peers()
	if again[0].String() != "10.244.1.5" {
		t.Fatalf("modifying the returned slice changed the stored list to %v", again)
	}
}

func TestConcurrentPutsAndReads(t *testing.T) {
	s := newServer(t, nil)
	h := s.Handler()
	var wg sync.WaitGroup
	for i := range 8 {
		wg.Add(2)
		go func() {
			defer wg.Done()
			serve(h, putPeers(fmt.Sprintf(`{"peers": ["10.244.%d.1", "10.244.%d.2"]}`, i, i)))
		}()
		go func() {
			defer wg.Done()
			if p, ok := s.Peers(); ok && len(p) != 2 {
				t.Errorf("observed a partial list %v", p)
			}
			serve(h, request{method: http.MethodGet, target: "/metrics"})
		}()
	}
	wg.Wait()
	if got := s.updates[resultAccepted].Load(); got != 8 {
		t.Fatalf("accepted %d, want 8", got)
	}
}

func TestNewRejectsInvalidOptions(t *testing.T) {
	tests := map[string]Options{
		"no payload":             {LargePayloadBytes: 0, HostIP: netip.MustParseAddr(hostIP)},
		"neither host nor token": {LargePayloadBytes: 1},
	}
	for name, opts := range tests {
		if _, err := New(opts); err == nil {
			t.Errorf("%s: New succeeded", name)
		}
	}
}

// TestOverTheWire runs the handler on a real listener, so the client's source address, framing
// and Content-Length come from net/http rather than from httptest.
func TestOverTheWire(t *testing.T) {
	s := newServer(t, func(o *Options) {
		o.HostIP = netip.MustParseAddr("127.0.0.1")
		o.LargePayloadBytes = 9000
	})
	srv := httptest.NewServer(s.Handler())
	t.Cleanup(srv.Close)
	client := srv.Client()

	type response struct {
		status        int
		contentLength int64
		body          string
	}
	do := func(method, path, contentType, body string) response {
		t.Helper()
		req, err := http.NewRequestWithContext(context.Background(), method, srv.URL+path, strings.NewReader(body))
		if err != nil {
			t.Fatalf("new request: %v", err)
		}
		if contentType != "" {
			req.Header.Set("Content-Type", contentType)
		}
		resp, err := client.Do(req)
		if err != nil {
			t.Fatalf("%s %s: %v", method, path, err)
		}
		defer func() { _ = resp.Body.Close() }()
		b, err := io.ReadAll(resp.Body)
		if err != nil {
			t.Fatalf("read body: %v", err)
		}
		return response{status: resp.StatusCode, contentLength: resp.ContentLength, body: string(b)}
	}

	if r := do(http.MethodGet, "/ok", "", ""); r.status != http.StatusOK || r.body != "ok" {
		t.Fatalf("GET /ok = %d %q", r.status, r.body)
	}
	if r := do(http.MethodHead, "/ok", "", ""); r.status != http.StatusOK || r.body != "" {
		t.Fatalf("HEAD /ok = %d with %d body bytes", r.status, len(r.body))
	}
	if r := do(http.MethodGet, "/large", "", ""); r.status != http.StatusOK || len(r.body) != 9000 || r.contentLength != 9000 {
		t.Fatalf("GET /large = %d, %d bytes, Content-Length %d", r.status, len(r.body), r.contentLength)
	}
	if r := do(http.MethodPut, "/peers", "application/json", `{"peers": ["10.244.1.5"]}`); r.status != http.StatusNoContent {
		t.Fatalf("PUT /peers from 127.0.0.1 = %d %q", r.status, r.body)
	}
	if got, ok := s.Peers(); !ok || len(got) != 1 {
		t.Fatalf("Peers = %v, %v", got, ok)
	}
	if r := do(http.MethodGet, "/metrics", "", ""); r.status != http.StatusOK || !strings.Contains(r.body, "kubepulse_canary_peers 1\n") {
		t.Fatalf("GET /metrics = %d:\n%s", r.status, r.body)
	}
}

func peerList(n int) string {
	peers := make([]string, n)
	for i := range peers {
		peers[i] = fmt.Sprintf(`"10.%d.%d.%d"`, 1+i/65536, (i/256)%256, i%256)
	}
	return `{"peers": [` + strings.Join(peers, ",") + `]}`
}

func addrStrings(addrs []netip.Addr) []string {
	out := make([]string, len(addrs))
	for i, a := range addrs {
		out[i] = a.String()
	}
	return out
}

func resultIndex(t *testing.T, name string) result {
	t.Helper()
	for i, n := range resultNames {
		if n == name {
			return result(i)
		}
	}
	t.Fatalf("unknown result %q", name)
	return 0
}
